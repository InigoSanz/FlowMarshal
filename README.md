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

> **Estado: fase 5.** Sobre las fases 1 a 4 (diagnóstico, tareas, checkpoints,
> worktrees aislados y planificación) se añade la **ejecución gestionada**:
> FlowMarshal lanza de verdad los CLI que tienes instalados, en paralelo, cada
> uno en su worktree, y registra lo que hicieron.
>
> Qué puede hacer cada CLI **se observa** de su `--version` y su `--help`, no se
> presupone: ejecuta `flowmarshal agent probe` y lo verás para tu equipo. Un
> agente que no esté instalado sale `UNAVAILABLE` y ahí no ejecuta, no planifica
> y no revisa.
>
> Y FlowMarshal **nunca pasa un flag que desactive los permisos o el sandbox de
> un proveedor**: si la única forma de que escriba es desarmarlo, no implementa
> hasta la fase 6, aunque esté instalado.
>
> Un agente que termina limpio **no completa su asignación**: la deja esperando
> a que una persona la acepte. La verificación automática llega en la fase 7.
>
> Todavía no hay sesión interactiva PTY, integración de ramas ni motor de
> verificación. Consulta [`docs/backlog.md`](docs/backlog.md).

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

# Capturar evidencia y transferir el trabajo
uv run flowmarshal checkpoint create FM-20260806-A1B2C3D4 --assignment ASG-7K3MQ9WZ
uv run flowmarshal handoff FM-20260806-A1B2C3D4 --from-assignment ASG-7K3MQ9WZ --to-agent fake

# Reconstruir o verificar la proyeccion
uv run flowmarshal task rebuild-state FM-20260806-A1B2C3D4
uv run flowmarshal task rebuild-state FM-20260806-A1B2C3D4 --check

# --- Workspaces aislados (fase 3) ---

# Declarar una asignacion sin arrancar nada
uv run flowmarshal task assign FM-20260806-A1B2C3D4 --agent fake

# Crear su rama y su worktree
uv run flowmarshal workspace prepare FM-20260806-A1B2C3D4 --assignment ASG-7K3MQ9WZ

# Arrancar el agente dentro de ese worktree
uv run flowmarshal task start FM-20260806-A1B2C3D4 --assignment ASG-7K3MQ9WZ

# Atajo: crear, preparar y arrancar de una vez
uv run flowmarshal task start FM-20260806-A1B2C3D4 --agent fake

# Inspeccionar, reconciliar y retirar
uv run flowmarshal workspace list FM-20260806-A1B2C3D4
uv run flowmarshal workspace show FM-20260806-A1B2C3D4 --workspace WS-2VBN8HTR
uv run flowmarshal workspace reconcile FM-20260806-A1B2C3D4 --check
uv run flowmarshal workspace remove FM-20260806-A1B2C3D4 --workspace WS-2VBN8HTR

# Preparar la rama de integracion (fase 7 la usara para fusionar)
uv run flowmarshal workspace prepare-integration FM-20260806-A1B2C3D4

# --- Planificacion y reparto (fase 4) ---

# Pedir una propuesta. No crea nada: es un documento
uv run flowmarshal plan generate FM-20260806-A1B2C3D4 --coordinator fake

# O escribir el plan a mano e importarlo
uv run flowmarshal plan import FM-20260806-A1B2C3D4 --file plan.yaml

# Leer, validar y ver los niveles paralelizables
uv run flowmarshal plan list FM-20260806-A1B2C3D4
uv run flowmarshal plan show FM-20260806-A1B2C3D4 --plan PLAN-7QK3M2XA
uv run flowmarshal plan validate FM-20260806-A1B2C3D4 --plan PLAN-7QK3M2XA --strict
uv run flowmarshal plan graph FM-20260806-A1B2C3D4 --plan PLAN-7QK3M2XA

# Corregir: cada cambio es una revision nueva, la anterior no se toca
uv run flowmarshal plan revise FM-20260806-A1B2C3D4 --plan PLAN-7QK3M2XA --file plan.yaml --reason "Dividir por capas"
uv run flowmarshal plan regenerate FM-20260806-A1B2C3D4 --plan PLAN-7QK3M2XA

# Aprobar una revision CONCRETA: aqui nacen las asignaciones, todas a la vez
uv run flowmarshal plan approve FM-20260806-A1B2C3D4 --plan PLAN-7QK3M2XA --revision 2 --yes
uv run flowmarshal plan reject FM-20260806-A1B2C3D4 --plan PLAN-7QK3M2XA --reason "Prefiero por capas"

# Ver que puede arrancar y que espera a que
uv run flowmarshal task assignments FM-20260806-A1B2C3D4

# Cerrar una asignacion del agente falso (solo desarrollo)
uv run flowmarshal task complete-assignment FM-20260806-A1B2C3D4 --assignment ASG-7K3MQ9WZ --summary "Endpoint listo"

# --- Ejecucion con agentes reales (fase 5) ---

# Que sabe hacer cada CLI instalado. No envia prompts ni consume cuota
uv run flowmarshal agent probe
uv run flowmarshal agent probe claude --evidence

# Ver que se ejecutaria, sin lanzar nada
uv run flowmarshal run FM-20260806-A1B2C3D4 --dry-run

# Ejecutar en paralelo lo que el plan permita
uv run flowmarshal run FM-20260806-A1B2C3D4 --max-parallel 2
uv run flowmarshal run FM-20260806-A1B2C3D4 --assignment ASG-7K3MQ9WZ
uv run flowmarshal run FM-20260806-A1B2C3D4 --model claude=<modelo>

# Inspeccionar los procesos lanzados
uv run flowmarshal execution list FM-20260806-A1B2C3D4
uv run flowmarshal execution show FM-20260806-A1B2C3D4 --execution EXEC-4T7BQ1ZC
uv run flowmarshal logs FM-20260806-A1B2C3D4 --assignment ASG-7K3MQ9WZ --stream stdout

# Otro turno del mismo agente, o aceptar su trabajo
uv run flowmarshal task continue-assignment FM-20260806-A1B2C3D4 --assignment ASG-7K3MQ9WZ --message "Usa la alternativa B"
uv run flowmarshal task accept-assignment FM-20260806-A1B2C3D4 --assignment ASG-7K3MQ9WZ

# Recuperar ejecuciones que quedaron colgadas tras un cierre brusco
uv run flowmarshal execution reconcile FM-20260806-A1B2C3D4 --check
uv run flowmarshal execution reconcile FM-20260806-A1B2C3D4 --repair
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

Cada tarea vive en su propio directorio bajo la raíz de datos, y cada línea de
trabajo obtiene un worktree aislado:

```text
%LOCALAPPDATA%\FlowMarshal\
├── tasks\FM-20260806-A1B2C3D4\
│   ├── task.yaml        contrato, inmutable tras crearse
│   ├── state.yaml       proyeccion, reconstruible en cualquier momento
│   ├── events.jsonl     historial canonico, append-only
│   ├── checkpoints\
│   ├── plans\           revisiones inmutables, una por propuesta
│   ├── workspaces\      metadatos auxiliares, uno por workspace
│   ├── logs\
│   └── prompts\
└── w\<repo-hash>\<task-short>\<workspace-short>\   el worktree en si
```

Tres reglas gobiernan el sistema:

- **`events.jsonl` manda** sobre la intención. `state.yaml` es una caché
  derivada; si desaparece o discrepa, se regenera con
  `flowmarshal task rebuild-state`.
- **Git manda** sobre la existencia real de un worktree. FlowMarshal nunca
  afirma que uno existe porque aparezca en `state.yaml`.
- **El checkout del usuario no se modifica nunca.** Los agentes trabajan en su
  worktree; los checkpoints capturan evidencia desde ahí.

Una asignación es un turno de un agente; un workspace es una línea de trabajo.
Un relevo deja el origen en `HANDED_OFF` —nunca en `COMPLETED`, no terminó el
trabajo, lo pasó—, crea el destino en `READY` y **reutiliza el mismo worktree**,
con los cambios sin confirmar que ya hubiera dentro.

Detalles completos en [`docs/task-lifecycle.md`](docs/task-lifecycle.md),
[`docs/workspace-lifecycle.md`](docs/workspace-lifecycle.md),
[`docs/worktree-safety.md`](docs/worktree-safety.md) y
[`docs/checkpoint-format.md`](docs/checkpoint-format.md).

### Agentes reales

Lo que FlowMarshal puede pedirle a cada agente sale de sondear **el binario que
tienes instalado**, no de una lista fija:

```powershell
uv run flowmarshal agent probe
```

Un agente `UNAVAILABLE` —no instalado, o deshabilitado— no hace nada en esa
máquina. Uno instalado ofrece lo que documente su versión, y puede cambiar al
actualizarlo.

Sobre esa base, FlowMarshal solo lo conduce automáticamente para **escribir**
cuando su versión ofrece un modo acotado al workspace. Nunca pasa
`--dangerously-skip-permissions`, `--dangerously-bypass-approvals-and-sandbox`,
`--sandbox danger-full-access`, `--yolo` ni equivalentes: si esa fuera la única
forma de que escribiese, no implementa hasta la fase 6, y `agent probe` dice por
qué.

Un agente que termina bien deja su asignación en `WAITING_FOR_USER`. Tú la
aceptas después de mirar el diff y los avisos de alcance. Mientras un `run` está
en marcha, `status` y `logs` siguen funcionando desde otra terminal; un segundo
comando que escriba se rechaza diciendo quién tiene la tarea.

Detalles en [`docs/managed-execution.md`](docs/managed-execution.md),
[`docs/agent-capabilities.md`](docs/agent-capabilities.md),
[`docs/execution-lifecycle.md`](docs/execution-lifecycle.md) y
[`docs/provider-safety.md`](docs/provider-safety.md).

### Planes

Un plan reparte una tarea entre varios agentes, y **es solo una propuesta**:
mientras no se apruebe una revisión concreta no existe ninguna asignación,
ninguna rama, ningún worktree y ningún proceso.

Cada revisión se escribe una vez y no se toca nunca más; su digest es el SHA-256
de los bytes del fichero, comprobable con `Get-FileHash`. Aprobar emite **un solo
evento** con todas las asignaciones dentro, así que no existe ningún estado en el
que medio plan esté aprobado. Un error de validación —un ciclo de dependencias,
dos agentes dueños del mismo directorio— **no se puede saltar con ningún flag**.

Detalles en [`docs/planning-lifecycle.md`](docs/planning-lifecycle.md),
[`docs/plan-schema.md`](docs/plan-schema.md),
[`docs/path-ownership.md`](docs/path-ownership.md) y
[`docs/planning-context.md`](docs/planning-context.md).

### Configuración de workspaces

```yaml
workspace:
  root: null                    # null usa %LOCALAPPDATA%\FlowMarshal\w
  path_warning_threshold: 200   # margen de 60 caracteres bajo el MAX_PATH de Windows
```

Si trabajas con proyectos muy anidados, una raíz más corta (`D:\w`) puede ser la
diferencia entre un worktree usable y uno que rompe al llegar al límite de ruta.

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
| [`docs/workspace-lifecycle.md`](docs/workspace-lifecycle.md) | Ramas, worktrees y aislamiento |
| [`docs/worktree-safety.md`](docs/worktree-safety.md) | Qué protege la retirada de un worktree |
| [`docs/checkpoint-format.md`](docs/checkpoint-format.md) | Qué guarda un checkpoint y por qué |
| [`docs/planning-lifecycle.md`](docs/planning-lifecycle.md) | Proponer, validar, revisar y aprobar un plan |
| [`docs/plan-schema.md`](docs/plan-schema.md) | Formato de un plan, campo a campo |
| [`docs/path-ownership.md`](docs/path-ownership.md) | Cómo se detecta que dos agentes chocarían |
| [`docs/planning-context.md`](docs/planning-context.md) | Qué ve un planificador de tu repositorio |
| [`docs/managed-execution.md`](docs/managed-execution.md) | Cómo se lanza y se vigila un CLI real |
| [`docs/agent-capabilities.md`](docs/agent-capabilities.md) | Qué sabe hacer cada CLI en tu máquina |
| [`docs/execution-lifecycle.md`](docs/execution-lifecycle.md) | Asignación vs ejecución, y sus estados |
| [`docs/provider-safety.md`](docs/provider-safety.md) | Qué protecciones no se desactivan, y por qué |
| [`docs/backlog.md`](docs/backlog.md) | Fases 6 a 8 |
| [`docs/pty-host.md`](docs/pty-host.md) | Contrato del host PTY en .NET |
| [`docs/adr/`](docs/adr/) | Decisiones de arquitectura |

---

## Licencia

Consulta [`LICENSE`](LICENSE).
