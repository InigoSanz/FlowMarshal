# FlowMarshal

Supervisor local de CLIs de agentes de programación para **Windows**.

FlowMarshal coordina las herramientas que ya tienes instaladas y autenticadas en tu
equipo:

| Agente      | Ejecutable |
| ----------- | ---------- |
| Claude Code | `claude`   |
| OpenAI Codex CLI | `codex` |
| Cursor Agent CLI | `agent` |
| Google Antigravity CLI | `agy` |

FlowMarshal **no** usa las API de los proveedores ni gestiona sus tokens. Ejecuta
los comandos locales con las sesiones y suscripciones que ya tienes.

> **Estado: fase 2.** A la base técnica de la fase 1 (diagnóstico,
> configuración, registro de agentes, ejecución de procesos) se suma el ciclo de
> vida de tareas: contratos, eventos append-only, proyección de estado,
> checkpoints con evidencia Git y relevo manual entre agentes.
>
> Todavía **no** se ejecutan `claude`, `codex`, `agent` ni `agy`: el único agente
> ejecutable es el interno `fake`. Tampoco hay worktrees, ejecución paralela,
> integración ni sesión interactiva PTY. Consulta
> [`docs/backlog.md`](docs/backlog.md) para el plan por fases.

---

## Requisitos

- Windows 10/11.
- PowerShell 5.1 o PowerShell 7+, o CMD.
- [`uv`](https://docs.astral.sh/uv/) (gestiona también el intérprete de Python).
- Git en el `PATH`.

Python 3.13 **no** necesita estar preinstalado: `uv` lo descarga si falta.

### Instalar `uv`

```powershell
winget install --id astral-sh.uv -e
```

O bien:

```powershell
powershell -ExecutionPolicy Bypass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

Cierra y vuelve a abrir la terminal para que el `PATH` se actualice.

---

## Instalación desde el repositorio

```powershell
git clone <url-del-repositorio> flowmarshal
cd flowmarshal
uv sync
```

`uv sync` crea `.venv`, instala las dependencias y el propio paquete en modo
editable. La ruta del repositorio puede contener espacios.

### Comprobar que funciona

```powershell
uv run flowmarshal --version
uv run flowmarshal doctor
```

---

## Uso

Todos los comandos se ejecutan con `uv run` desde la raíz del repositorio, o
directamente como `flowmarshal` si activas el entorno virtual.

```powershell
# Version
uv run flowmarshal --version

# Diagnostico del entorno
uv run flowmarshal doctor

# Crear .flowmarshal/ en el repositorio actual
uv run flowmarshal init
uv run flowmarshal init --force

# Configuracion efectiva (global + proyecto)
uv run flowmarshal config show

# Agentes configurados
uv run flowmarshal agent list

# Comprobar un agente concreto
uv run flowmarshal agent probe claude
uv run flowmarshal agent probe codex
uv run flowmarshal agent probe cursor
uv run flowmarshal agent probe antigravity
uv run flowmarshal agent probe fake

# --- Ciclo de vida de tareas (fase 2) ---

# Crear una tarea en el repositorio actual
uv run flowmarshal task create "Implementar gestion de devoluciones"

# Listar, inspeccionar y seguir
uv run flowmarshal task list
uv run flowmarshal task show FM-20260806-A1B2C3D4
uv run flowmarshal status FM-20260806-A1B2C3D4
uv run flowmarshal logs FM-20260806-A1B2C3D4

# Arrancar una asignacion con el agente interno
uv run flowmarshal task start FM-20260806-A1B2C3D4 --agent fake

# Capturar evidencia y transferir el trabajo
uv run flowmarshal checkpoint create FM-20260806-A1B2C3D4 --assignment ASG-7K3MQ9WZ
uv run flowmarshal handoff FM-20260806-A1B2C3D4 --from-assignment ASG-7K3MQ9WZ --to-agent fake

# Reconstruir o verificar la proyeccion
uv run flowmarshal task rebuild-state FM-20260806-A1B2C3D4
uv run flowmarshal task rebuild-state FM-20260806-A1B2C3D4 --check
```

Añade `--verbose` a cualquier comando para activar logs de depuración:

```powershell
uv run flowmarshal --verbose doctor
```

### Activar el entorno virtual (opcional)

PowerShell:

```powershell
.\.venv\Scripts\Activate.ps1
flowmarshal doctor
```

CMD:

```bat
.venv\Scripts\activate.bat
flowmarshal doctor
```

Si PowerShell bloquea el script de activación:

```powershell
Set-ExecutionPolicy -Scope CurrentUser -ExecutionPolicy RemoteSigned
```

### Lanzadores incluidos

No requieren activar el entorno ni recordar `uv run`:

```powershell
.\scripts\flowmarshal.ps1 doctor
```

```bat
scripts\flowmarshal.cmd doctor
```

---

## Comandos

### `flowmarshal doctor`

Inspecciona el entorno y muestra una tabla. **Continúa aunque falten
herramientas**: informar de lo que no está instalado es precisamente su función.

Comprueba: sistema operativo, versión de Python, directorio actual, `git`,
`claude`, `codex`, `agent`, `agy`, `docker`, Docker Compose, el host PTY
configurado, si el directorio pertenece a un repositorio Git, la rama actual, el
remote `origin` y los cambios pendientes.

```text
  Check              Status          Detail
 ─────────────────────────────────────────────────────────────────────
  Operating System   OK              Windows 11 (AMD64)
  Python             OK              3.13.2
  Working Directory  INFO            C:\Repositorio Personal\flowmarshal
  Git                OK              git version 2.51.0.windows.1
  Claude             OK              2.0.76 (Claude Code)
  Codex              OK              codex-cli 0.146.1
  Cursor Agent       NOT FOUND       'agent' is not on PATH.
  Antigravity        OK              agy 1.1.10
  Docker             OK              Docker version 28.0.4
  Docker Compose     OK              Docker Compose version v2.34.0
  PTY Host           NOT INSTALLED   Not configured. Interactive sessions...
  Repository         OK              flowmarshal (C:/Repositorio Personal/flowmarshal)
  Git Branch         OK              dev-phase1 @ 5c63219
  Remote origin      INFO            No 'origin' remote configured.
  Pending changes    WARNING         12 uncommitted entries
```

Códigos de salida: `0` siempre que las comprobaciones se hayan podido ejecutar
(aunque falten herramientas); `1` si alguna comprobación falló internamente.

### `flowmarshal init`

Crea, en la raíz del repositorio Git (o en el directorio actual si no hay
repositorio):

```text
.flowmarshal/
├── project.yaml        Configuracion del proyecto (prevalece sobre la global)
├── verification.yaml   Comandos de verificacion, como listas de argumentos
├── instructions.md     Instrucciones que se entregan a los agentes
└── .gitignore          Excluye el estado local generado
```

Los archivos existentes **no se sobrescriben** salvo con `--force`.

### `flowmarshal config show`

Muestra las capas de configuración y el resultado efectivo, validado con
Pydantic:

1. `%USERPROFILE%\.flowmarshal\config.yaml` (global)
2. `<repositorio>\.flowmarshal\project.yaml` (proyecto, **prevalece**)

La fusión es profunda: un proyecto puede redefinir solo `agents.codex.model` sin
repetir el resto del archivo.

### `flowmarshal agent list`

```text
claude       executable=claude
codex        executable=codex
cursor       executable=agent
antigravity  executable=agy
fake         executable=internal
```

`fake` es un agente interno que no ejecuta nada externo: existe para probar el
flujo sin consumir cuota ni requerir autenticación.

### `flowmarshal agent probe <agente>`

Comprueba si el ejecutable está disponible y, cuando procede, consulta su
versión. Que un CLI no soporte `--version` o devuelva un código distinto de cero
se informa, no provoca una excepción. Sale con `1` si el agente no se puede
usar.

---

## Configuración

### Global — `%USERPROFILE%\.flowmarshal\config.yaml`

```yaml
version: 1

agents:
  claude:
    executable: claude
    enabled: true
    model: null
  codex:
    executable: codex
    enabled: true
  cursor:
    executable: agent      # en algunas instalaciones es 'cursor-agent'
    enabled: true
  antigravity:
    executable: agy
    enabled: true

defaults:
  coordinator: claude
  integration_agent: codex
  require_approval_before_push: true
  auto_handoff_on_quota: false

storage:
  root: "${LOCALAPPDATA}\\FlowMarshal"

pty:
  enabled: true
  host_path: null
```

### Proyecto — `<repositorio>\.flowmarshal\project.yaml`

Lo genera `flowmarshal init`. Solo necesita contener lo que cambie respecto a la
configuración global.

### Variables de entorno

| Variable | Efecto |
| --- | --- |
| `FLOWMARSHAL_HOME` | Sustituye `%USERPROFILE%\.flowmarshal` como directorio de configuración global. |
| `FLOWMARSHAL_CONFIG_FILE` | Sustituye la ruta completa del `config.yaml` global. |
| `FLOWMARSHAL_STORAGE_ROOT` | Sustituye `%LOCALAPPDATA%\FlowMarshal` como raíz de datos (tareas, eventos, checkpoints). |

> `FLOWMARSHAL_STORAGE_ROOT` no es solo una comodidad: en Windows,
> `platformdirs` resuelve la carpeta de datos locales a través de la API Win32 y
> **no** lee `%LOCALAPPDATA%`, así que cambiar esa variable no redirige nada.

---

## Ciclo de vida de tareas

Cada tarea vive en su propio directorio bajo la raíz de datos:

```text
%LOCALAPPDATA%\FlowMarshal\tasks\FM-20260806-A1B2C3D4\
├── task.yaml        contrato, inmutable tras crearse
├── state.yaml       proyeccion, reconstruible en cualquier momento
├── events.jsonl     historial canonico, append-only
├── checkpoints\
├── logs\
└── prompts\
```

La regla que lo gobierna todo: **`events.jsonl` manda**. `state.yaml` es una
caché derivada; si desaparece o discrepa, se regenera con
`flowmarshal task rebuild-state`.

Un relevo deja la asignación de origen en `HANDED_OFF` —nunca en `COMPLETED`, no
terminó el trabajo, lo pasó— y crea la de destino en `READY`, sin arrancarla.

Detalles completos en [`docs/task-lifecycle.md`](docs/task-lifecycle.md) y
[`docs/checkpoint-format.md`](docs/checkpoint-format.md).

---

## Desarrollo

Comandos de calidad, todos obligatorios antes de dar por terminado un cambio:

```powershell
uv sync
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run mypy src
```

Con cobertura:

```powershell
uv run pytest --cov=flowmarshal --cov-report=term-missing
```

Aplicar formato:

```powershell
uv run ruff format .
uv run ruff check . --fix
```

Las pruebas **nunca invocan** `claude`, `codex`, `agent` ni `agy`: usan
`FakeProcessRunner` y `FakeAgentAdapter`. Las pruebas de integración de Git
crean repositorios temporales reales y se omiten automáticamente si `git` no
está disponible.

---

## Documentación

| Documento | Contenido |
| --- | --- |
| [`PROJECT_GUIDE.md`](PROJECT_GUIDE.md) | Guía maestra del producto |
| [`docs/architecture.md`](docs/architecture.md) | Capas, contratos y flujo de ejecución |
| [`docs/task-lifecycle.md`](docs/task-lifecycle.md) | Tareas, eventos, estados y relevo |
| [`docs/checkpoint-format.md`](docs/checkpoint-format.md) | Qué guarda un checkpoint y por qué |
| [`docs/backlog.md`](docs/backlog.md) | Fases 3 a 8 |
| [`docs/pty-host.md`](docs/pty-host.md) | Contrato del host PTY en .NET |
| [`docs/adr/`](docs/adr/) | Decisiones de arquitectura |

---

## Licencia

Consulta [`LICENSE`](LICENSE).
