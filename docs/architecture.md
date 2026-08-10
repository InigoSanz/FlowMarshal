# Arquitectura

Este documento describe **lo que existe hoy** (fases 1 a 5). Para el producto
completo, consulta [`../PROJECT_GUIDE.md`](../PROJECT_GUIDE.md); para lo que
falta, [`backlog.md`](backlog.md). Los ciclos de vida tienen sus propios
documentos: [`task-lifecycle.md`](task-lifecycle.md),
[`workspace-lifecycle.md`](workspace-lifecycle.md),
[`planning-lifecycle.md`](planning-lifecycle.md) y
[`execution-lifecycle.md`](execution-lifecycle.md).

---

## 1. Principio rector

FlowMarshal se organiza en cuatro capas con una dirección de dependencia
estricta:

```text
┌──────────────────────────────────────────────────────────────┐
│  Presentación      flowmarshal.cli · flowmarshal.ui          │
│  Typer + Rich. Interpreta comandos y dibuja resultados.      │
│  NUNCA lanza procesos ni abre archivos.                      │
└──────────────────────────────┬───────────────────────────────┘
                               │ depende de
┌──────────────────────────────▼───────────────────────────────┐
│  Aplicación        flowmarshal.application                   │
│  Casos de uso. Orquesta dominio e infraestructura.           │
└──────────────────────────────┬───────────────────────────────┘
                               │ depende de
┌──────────────────────────────▼───────────────────────────────┐
│  Infraestructura   flowmarshal.processes · .git · .config    │
│                    flowmarshal.agents · .storage             │
│                    flowmarshal.diagnostics                   │
│  Implementa los contratos del dominio. Toca el SO.           │
└──────────────────────────────┬───────────────────────────────┘
                               │ depende de
┌──────────────────────────────▼───────────────────────────────┐
│  Dominio           flowmarshal.domain · flowmarshal.errors   │
│                    flowmarshal.projection                    │
│                    flowmarshal.planning                      │
│  Modelos y contratos. Sin E/S, sin dependencias hacia        │
│  arriba, sin conocimiento de Typer, Rich ni subprocess.      │
└──────────────────────────────────────────────────────────────┘
```

`flowmarshal.domain` no importa nada de las otras capas, y
`flowmarshal.projection` y `flowmarshal.planning` solo importan dominio. Esta
regla es lo que permite sustituir cualquier pieza por un doble en las pruebas.

`flowmarshal.planning` lo añadió la fase 4: análisis de dependencias, validación
de planes y serialización canónica. Es lógica pura —el mismo plan produce
siempre el mismo informe y el mismo digest— y por eso vive en el dominio y no en
la aplicación.

La capa de **aplicación** la añadió la fase 2. Antes, un comando Typer podía
razonablemente llamar a la infraestructura directamente porque no había lógica
entre medias. Con tareas, eventos y proyecciones sí la hay, y dejarla en los
comandos habría hecho imposible probarla sin `CliRunner`.

---

## 2. Contratos

Cada abstracción tiene al menos una implementación real y una falsa o
instrumentable.

| Contrato | Definido en | Implementaciones |
| --- | --- | --- |
| `ProcessRunner` | `domain/process.py` | `AsyncioProcessRunner`, `FakeProcessRunner` |
| `AgentAdapter` | `domain/agents.py` | `Claude`/`Codex`/`Cursor`/`Antigravity`, `FakeAgentAdapter` |
| `ExecutableAgentAdapter` | `domain/execution.py` | `FakeAgentAdapter` (solo) |
| `PlanningAgentAdapter` | `domain/planning.py` | `FakeAgentAdapter` + los cuatro CLI |
| `ManagedAgentAdapter` | `domain/managed.py` | `Claude`/`Codex`/`Cursor`/`Antigravity` |
| `AgentInvocationBuilder` | `domain/invocation.py` | Cada adaptador gestionado |
| `AgentStreamParser` | `domain/agent_events.py` | `ClaudeStream`, `CodexJsonl`, `Text` |
| `ExecutionRepository` | `storage/execution_repository.py` | `FileSystemExecutionRepository` |
| `TaskLeaseManager` | `storage/lease.py` | `FileTaskLeaseManager` |
| `ConfigurationLoader` | `config/loader.py` | `YamlConfigurationLoader` |
| `Clock` | `domain/clock.py` | `SystemClock`, `FixedClock` |
| `IdGenerator` | `domain/ids.py` | `SecretsIdGenerator`, `SequentialIdGenerator` |
| `EventStore` | `storage/event_store.py` | `JsonlEventStore` |
| `TaskRepository` | `storage/task_repository.py` | `FileSystemTaskRepository` |
| `CheckpointRepository` | `storage/checkpoint_repository.py` | `FileSystemCheckpointRepository` |
| `WorkspaceRepository` | `storage/workspace_repository.py` | `FileSystemWorkspaceRepository` |
| `PlanRepository` | `storage/plan_repository.py` | `FileSystemPlanRepository` |
| `GitClient` | `domain/git.py` | `GitCliClient` |
| `DiagnosticCheck` | `domain/diagnostics.py` | 11 comprobaciones en `diagnostics/checks.py` |

Se implementan como clases base abstractas, no como `typing.Protocol`. El
motivo es práctico: las clases base permiten heredar comportamiento común
(`ExternalCliAgentAdapter`, `BaseCheck`) y mantienen `isinstance` utilizable.

### 2.1 `ProcessRunner`

```python
class ProcessRunner:
    async def run(self, request: ProcessRequest) -> ProcessResult: ...
```

Reglas que respeta toda implementación:

- **Los comandos son listas.** `ProcessRequest.command: list[str]`, validado con
  `min_length=1`. No existe ninguna ruta de código que acepte una cadena.
- **No lanza excepciones por fallos esperados.** Un ejecutable ausente, un
  código de salida distinto de cero o un timeout se comunican mediante
  `ProcessOutcome`, no mediante `raise`.
- **`asyncio.CancelledError` sí se propaga**, pero solo después de haber
  terminado el árbol de procesos.
- **Nunca se registran valores de variables de entorno**, solo sus nombres.

`ProcessOutcome`:

| Valor | Significado |
| --- | --- |
| `COMPLETED` | El proceso terminó. Consulta `exit_code`. |
| `TIMED_OUT` | Se agotó el plazo y se mató el árbol. |
| `NOT_FOUND` | `command[0]` no se pudo resolver en el `PATH`. |
| `FAILED_TO_START` | Se resolvió, pero el SO no pudo lanzarlo. |

### 2.2 Los tres contratos de agente

`AgentAdapter` declara metadatos, capacidades y `probe()`. Lo implementan los
cuatro adaptadores reales y el falso.

`ExecutableAgentAdapter` lo extiende con `start()`,
`create_checkpoint_contribution()` y `cancel()`. En la fase 2 **solo lo
implementa `FakeAgentAdapter`**: un adaptador que anuncia `start()` y luego lanza
`NotImplementedError` sería peor que uno que no lo anuncia, porque el fallo
aparecería en tiempo de ejecución en vez de al comprobar tipos. Ver
[ADR-0007](adr/0007-executable-agent-adapter.md).

Los llamantes estrechan el tipo en un único sitio,
`TaskServices.executable_agent()`, que lanza `AgentNotExecutableError` con un
mensaje que dice qué hacer, no qué método falta.

`PlanningAgentAdapter` lo añadió la fase 4 con `propose_plan()`. Es un tercer
contrato **independiente**, no una extensión del anterior: un CLI puede razonar
bien sobre un reparto y ser imposible de conducir sin terminal, o al revés. En la
fase 4 solo lo implementa `FakeAgentAdapter`, y quien planifica estrecha con
`isinstance` y lanza `AgentCannotPlanError` si no. Ver
[ADR-0012](adr/0012-planning-agent-adapter.md).

| Contrato | Garantiza | Implementaciones (fase 5) |
| --- | --- | --- |
| `AgentAdapter` | metadatos, `probe` | los cinco |
| `ExecutableAgentAdapter` | `start`, checkpoints, `cancel` **en proceso** | solo `fake` |
| `PlanningAgentAdapter` | `propose_plan` | `fake` y los CLI que lo permitan |
| `ManagedAgentAdapter` | sondeo, invocación, parser, evidencias | los cuatro CLI |

`ManagedAgentAdapter` es el contrato de la fase 5: un agente que FlowMarshal
conduce **como proceso externo**. No ejecuta nada él mismo - dice qué ejecutar,
cómo leer la respuesta y cómo son sus fallos; lanzar es cosa del supervisor a
través de `ProcessRunner` ([ADR-0014](adr/0014-managed-agent-execution.md)).

Qué puede hacer cada CLI **no se declara, se observa**: `probe_runtime` lee
`--version` y `--help` y produce una `AgentRuntimeCapabilities`. Cuando la
configuración y la sonda discrepan, gana la sonda
([ADR-0013](adr/0013-runtime-agent-capability-probing.md)), y FlowMarshal nunca
emite un flag que desactive las protecciones de un proveedor
([ADR-0016](adr/0016-safe-headless-provider-policy.md)).

`ExternalCliAgentAdapter` concentra toda la lógica de sondeo; las cuatro
subclases reales solo aportan identidad y capacidades declaradas.

### 2.2.1 Las ejecuciones son valores

`AgentExecution` es un `dataclass(frozen=True)`, no un manejador vivo. Cada
comando de FlowMarshal es un proceso independiente: cuando corre
`checkpoint create`, el proceso que ejecutó `task start` terminó hace rato. Por
eso las ejecuciones se **reconstruyen** desde la asignación persistida
(`application/executions.py`) y los adaptadores están escritos para aceptarlas
así.

### 2.3 `ConfigurationLoader`

Tres capas, de menor a mayor precedencia:

1. valores por defecto integrados (`default_agent_settings()`);
2. `%USERPROFILE%\.flowmarshal\config.yaml`;
3. `<repositorio>\.flowmarshal\project.yaml`.

La fusión es profunda y clave a clave. Los valores por defecto actúan como
**capa base real**, no como respaldo del modelo Pydantic: por eso un
`project.yaml` que solo redefine `agents.codex.model` no elimina a los otros
cuatro agentes. Para retirar un agente se usa `enabled: false`.

La validación ocurre **una sola vez, después de fusionar**, de modo que una capa
de proyecto no puede introducir una combinación inválida.

### 2.4 `GitClient`

Solo lectura: `version()`, `repository_root()`, `describe()`, y desde la fase 2
`head_commit()`, `current_branch()`, `status_changes()` y `diff()`. Se apoya en
`ProcessRunner`, así que no lanza procesos por su cuenta y es completamente
testeable con `FakeProcessRunner`.

`diff()` usa `ProcessRequest.binary_output`, que devuelve la salida **sin
decodificar**. Es el único punto del sistema que lo necesita: un parche
decodificado con una codificación tolerante y vuelto a codificar como UTF-8
puede cambiar de bytes, y un parche cuyos bytes cambiaron ya no se aplica.

`status_changes()` parsea `git status --porcelain=v1 -z`. El formato `-z` evita
que Git entrecomille rutas con espacios o acentos, a costa de que las entradas
de renombrado traigan un segundo campo: por eso no es un `split` a secas.

La fase 3 añadió ramas y worktrees; la fase 4, `list_tracked_files()`, que es la
**única** forma en que FlowMarshal se entera de qué contiene un repositorio: sale
de `git ls-files -z`, nunca de recorrer el disco
([`planning-context.md`](planning-context.md)). Commits e integración llegan en
la fase 7.

### 2.5 `DiagnosticCheck`

Una comprobación, una pregunta, un `CheckResult`. Nunca lanza excepciones por
una herramienta ausente. Si aun así lanza, `run_checks` la convierte en una fila
`ERROR` con el contexto registrado, sin abortar el resto.

Solo `ERROR` hace que `flowmarshal doctor` salga con código distinto de cero. Que
falte una herramienta es información, no un fallo: informar de ello es
precisamente para lo que existe el comando.

### 2.6 `EventStore` y `TaskProjector`

`events.jsonl` es el historial canónico de una tarea; `state.yaml` es una
proyección derivada y desechable. Detalle completo en
[ADR-0006](adr/0006-event-log-and-state-projection.md) y
[`task-lifecycle.md`](task-lifecycle.md); lo esencial:

- Una línea UTF-8 por evento, JSON compacto, `flush` y `os.fsync` antes de
  devolver éxito.
- Secuencia monotónica por tarea, elegida **dentro** de un `asyncio.Lock`
  **por tarea**, nunca uno global: en la fase 5 varios agentes trabajarán sobre
  tareas distintas y no deben esperarse entre sí.
- La garantía es de **un único proceso**. No hay protección entre procesos, y no
  se afirma que la haya. Lo que sí hay es detección: la lectura rechaza
  duplicados, huecos, desorden, tareas mezcladas y esquemas desconocidos,
  siempre nombrando la línea exacta.
- `TaskProjector` es puro: sin E/S, sin Git, sin reloj. La misma secuencia
  produce siempre el mismo estado, y rechaza historiales imposibles en lugar de
  inventar uno plausible.

### 2.6.1 Tres fuentes, tres autoridades

A partir de la fase 3 conviven tres descripciones de un workspace, y pueden
discrepar:

| Fuente | Autoridad sobre |
| --- | --- |
| `events.jsonl` | La **intención**: qué pidió FlowMarshal y cuándo |
| `workspaces/<id>.yaml` | Una **copia legible**, auxiliar y reconstruible |
| `git worktree list` | La **existencia real** del worktree |

FlowMarshal nunca afirma que un worktree existe porque aparezca en `state.yaml`.
Tras crear uno se le pregunta a Git —ruta, rama y HEAD— y solo entonces se anexa
`WORKSPACE_PREPARED`. `workspace list` muestra las dos columnas, `Recorded` y
`Git`, precisamente porque pueden no coincidir, y `workspace reconcile` existe
para cuando no coinciden.

### 2.6.2 Los artefactos de plan son inmutables

Una revisión de plan se escribe **una vez** y su digest es el SHA-256 de los
bytes exactos del fichero, comprobable con cualquier herramienta. Se verifica al
leer, y si el evento no se puede anexar después de escribir el artefacto, el
artefacto se borra. Detalle en
[ADR-0010](adr/0010-immutable-plan-revisions.md) y
[`planning-lifecycle.md`](planning-lifecycle.md).

Aprobar un plan emite **un solo evento** con todas las asignaciones dentro, con
sus identificadores ya resueltos: no existe ningún log en el que se pueda
observar medio plan aprobado, y el proyector nunca tiene que inventar un id
([ADR-0011](adr/0011-plan-approval-as-aggregate-event.md)).

### 2.7 Escrituras atómicas

Todo documento mutable (`state.yaml`, manifiestos de checkpoint) se reemplaza
con temporal en el mismo directorio → `flush` → `fsync` → `os.replace`. Un
lector ve la versión anterior o la nueva, nunca media.

En Windows `os.replace` es `MoveFileEx` con `MOVEFILE_REPLACE_EXISTING`, que es
atómico. El *directorio* no se puede sincronizar en Windows, así que un corte de
corriente justo después del reemplazo puede perder la entrada de directorio; se
acepta porque el log de eventos puede reconstruir cualquier cosa perdida así.

---

## 3. Estructura del paquete

```text
src/flowmarshal/
├── __init__.py            get_version()
├── __main__.py            python -m flowmarshal
├── errors.py              FlowMarshalError y descendientes
├── domain/
│   ├── process.py         ProcessRequest, ProcessResult, ProcessRunner
│   ├── agents.py          AgentId, AgentCapabilities, AgentAdapter
│   ├── execution.py       AgentExecution, ExecutableAgentAdapter, HandoffResult
│   ├── git.py             GitRepositoryInfo, GitEvidence, GitClient
│   ├── clock.py           Clock, UtcDatetime (aware UTC, serializa con Z)
│   ├── ids.py             IdGenerator (aleatorio, no un contador)
│   ├── tasks.py           TaskSpec, TaskState, TaskStatus
│   ├── assignments.py     Assignment, AssignmentStatus
│   ├── workspaces.py      Workspace, WorkspaceKind, WorkspaceStatus
│   ├── branch_policy.py   nombres de rama derivados SOLO de identificadores
│   ├── events.py          union discriminada de eventos + TaskEventFactory
│   ├── checkpoints.py     CheckpointManifest, contribucion del agente
│   ├── capabilities.py    lo que un CLI instalado sabe hacer, observado
│   ├── invocation.py      AgentInvocation + AgentInvocationBuilder
│   ├── managed.py         ManagedAgentAdapter + clasificacion de resultados
│   ├── agent_events.py    vocabulario neutral de eventos de proveedor
│   ├── runs.py            ExecutionRecord/Status/Outcome, sesiones
│   ├── scope.py           que cambio el agente frente a lo que reclamo
│   ├── redaction.py       redaccion de secretos conocidos, y sus limites
│   ├── plans.py           PlanDocument, PlanRevisionContent, TaskPlan
│   ├── path_claims.py     PathClaim + analisis conservador de solapamiento
│   ├── plan_validation.py severidades, codigos e informe
│   ├── planning.py        PlanningContext, PlanningAgentAdapter
│   ├── readiness.py       si una asignacion puede arrancar. DERIVADO
│   ├── diagnostics.py     CheckStatus, CheckResult, DiagnosticCheck
│   └── verification.py    VerificationSuite (usado por init, ejecutado en fase 7)
├── projection/
│   └── task_projector.py  eventos -> TaskState. PURO: sin E/S ni reloj
├── planning/
│   ├── dag.py             orden topologico y niveles paralelizables. PURO
│   ├── validator.py       checkers independientes. PURO
│   └── serializer.py      YAML canonico + digest SHA-256
├── application/
│   ├── dependencies.py    TaskServices, el paquete de dependencias
│   ├── create_task.py create_assignment.py start_assignment.py
│   ├── prepare_workspace.py  crea worktree + rama, con compensacion
│   ├── remove_workspace.py   retirada conservadora
│   ├── reconcile_workspaces.py
│   ├── create_checkpoint.py handoff.py rebuild_state.py
│   ├── supervisor.py      lanza un agente, lo vigila, registra el final
│   ├── run_task.py        el planificador de flowmarshal run
│   ├── capabilities.py    sondeo cacheado + config vs realidad
│   ├── execution_prompt.py  el contrato neutral que recibe el agente
│   ├── prompt_context.py  reune estado, Git y ficheros del proyecto
│   ├── accept_assignment.py  aceptacion humana provisional
│   ├── continue_assignment.py  otro turno del mismo agente
│   ├── execution_queries.py  listar, mostrar y reconciliar ejecuciones
│   ├── scope_check.py     comparacion posterior con los path claims
│   ├── plan_authoring.py  generate / import / revise / regenerate
│   ├── plan_revisions.py  escribe la revision y compensa si falla el evento
│   ├── approve_plan.py    previsualiza, aprueba, rechaza
│   ├── complete_assignment.py  solo para el agente falso
│   ├── planning_context.py contexto acotado + lista blanca de ficheros
│   ├── project_files.py   lee .flowmarshal/ del proyecto, a la defensiva
│   ├── queries.py workspace_queries.py plan_queries.py
│   ├── briefing.py        el prompt entregado a cada ejecucion
│   ├── executions.py      reconstruye AgentExecution desde disco
│   └── git_evidence.py    captura rama, HEAD, status y ambos diffs
├── storage/
│   ├── layout.py          rutas por tarea + validacion de ids
│   ├── workspace_paths.py rutas de worktree + LISTA BLANCA
│   ├── locks.py           KeyedLocks, un lock por clave
│   ├── atomic_file.py     temporal -> fsync -> os.replace
│   ├── event_store.py     JsonlEventStore, un lock por tarea
│   ├── task_repository.py contrato y proyeccion en YAML
│   ├── checkpoint_repository.py
│   ├── plan_repository.py revisiones inmutables + verificacion de digest
│   ├── execution_repository.py  runs/<EXEC-…>/, logs con tope y marcador
│   ├── lease.py           un solo escritor por tarea, lock del SO
│   └── workspace_repository.py
├── processes/
│   ├── executables.py     resolucion con PATHEXT
│   ├── encoding.py        decodificacion tolerante de la consola
│   ├── tree.py            terminacion del arbol de procesos (psutil)
│   ├── asyncio_runner.py  UNICO punto donde se lanza un proceso
│   └── fake.py            FakeProcessRunner
├── git/cli_client.py      GitCliClient
├── config/
│   ├── settings.py        RuntimeSettings (pydantic-settings, FLOWMARSHAL_*)
│   ├── paths.py           rutas conocidas
│   ├── models.py          FlowMarshalConfig y submodelos
│   ├── merge.py           deep_merge
│   ├── loader.py          YamlConfigurationLoader
│   └── scaffold.py        generacion de .flowmarshal/
├── agents/
│   ├── base.py            ExternalCliAgentAdapter
│   ├── managed_base.py    sondeo, deteccion por marcadores, planificacion
│   ├── safety.py          flags que FlowMarshal nunca emite
│   ├── parsers/           uno por proveedor: claude_stream, codex_jsonl, text
│   ├── claude.py codex.py cursor.py antigravity.py fake.py
│   └── registry.py        AgentRegistry, build_registry
├── diagnostics/
│   ├── context.py         DiagnosticContext (memoiza el estado del repo)
│   ├── checks.py          las 11 comprobaciones
│   └── runner.py          build_default_checks, run_checks
├── cli/
│   ├── app.py             aplicacion Typer
│   ├── context.py         composition root + handled_errors
│   ├── logging_setup.py
│   └── commands/          doctor.py init.py config.py agent.py
│                          task.py checkpoint.py handoff.py status.py logs.py
│                          workspace.py plan.py run.py execution.py
└── ui/
    ├── console.py
    ├── tables.py            fase 1
    ├── task_tables.py       fase 2
    ├── workspace_tables.py  fase 3
    ├── plan_tables.py       fase 4
    └── execution_tables.py  fase 5
```

---

## 4. Flujo de un comando

`flowmarshal doctor` como ejemplo representativo:

```text
1. Typer invoca cli/commands/doctor.py
2. build_context(): busca .flowmarshal hacia arriba, carga y valida la
   configuracion, construye AsyncioProcessRunner, GitCliClient y AgentRegistry
3. Se construye un DiagnosticContext (memoiza el estado del repositorio)
4. build_default_checks() arma la lista, con las filas de agente tomadas
   del registro y no de una lista fija
5. run_checks() las ejecuta con asyncio.gather, preservando el orden
6. ui/tables.py dibuja la tabla Rich
7. Codigo de salida: 1 solo si alguna comprobacion fallo internamente
```

Y `flowmarshal handoff`, que muestra la forma de la fase 2:

```text
1. Typer invoca cli/commands/handoff.py
2. build_context() cablea TaskServices: repositorio, event store, proyector,
   registro, cliente Git, reloj y generador de ids
3. HandoffService valida: la asignacion existe, pertenece a la tarea, es
   transferible, y el agente destino es ejecutable
4. Se captura el checkpoint  <- si falla, aqui se acaba todo
5. Se escribe el briefing del agente entrante
6. Se anexa UN SOLO evento HANDOFF_COMPLETED
7. Se reproyecta y se reemplaza state.yaml atomicamente
8. ui/task_tables.py dibuja ambos lados del relevo
```

El *composition root* está en `cli/context.py`. Ningún módulo de comando
construye un runner, un cliente Git, un adaptador o un repositorio: los recibe
ya cableados dentro de `AppContext.services`.

Los comandos Typer solo validan entrada superficial, resuelven dependencias,
invocan un servicio y renderizan. No ejecutan Git, no abren archivos, no
proyectan eventos, no generan ids y no manipulan YAML.

### Por qué se memoiza el estado del repositorio

Cuatro comprobaciones (`Repository`, `Git Branch`, `Remote origin`,
`Pending changes`) necesitan el mismo dato. Sin memoización serían 20
invocaciones de `git` en lugar de 5. `DiagnosticContext.repository()` protege la
caché con un `asyncio.Lock`, porque las comprobaciones se ejecutan en paralelo.

---

## 5. Windows

Decisiones tomadas específicamente por la plataforma objetivo:

| Problema | Solución |
| --- | --- |
| Rutas con espacios | Nunca se construyen líneas de comando; los argumentos viajan como lista y el SO no los vuelve a dividir. |
| `.exe`, `.cmd`, `.bat` | `shutil.which` aplica `PATHEXT`. Se pasa siempre la **ruta absoluta** resuelta, para que no haya duda de qué copia se ejecutó. |
| `npm.cmd`, `mvnw.cmd` | CPython ≥ 3.12.4 aplica las reglas de citado de `cmd.exe` a los argumentos de los batch (corrección de CVE-2024-1874). FlowMarshal exige Python 3.13, así que no necesita `shell=True` ni envolver en `cmd.exe /c`. |
| Codificación de consola | `decode_stream` intenta UTF-8 y después la codificación preferida del sistema, con reemplazo como último recurso. Una consola española produce cp850/cp1252 mientras los CLI modernos emiten UTF-8. |
| Árboles de procesos | `psutil` recorre los descendientes, hace `terminate`, espera y escala a `kill`. |
| `%USERPROFILE%`, `%LOCALAPPDATA%` | `expand_path` acepta `%VAR%`, `${VAR}` y `~`. |
| Nombres de usuario con acentos | La ruta `C:\Users\Iñigo` atraviesa todo el sistema; por eso los archivos se leen y escriben con `encoding` explícito. |

No se usa Bash. No hay ningún script `.sh`. Los lanzadores son
`scripts/flowmarshal.cmd` y `scripts/flowmarshal.ps1`.

`shell=True` no aparece en ningún punto del código. `os.system` tampoco.

---

## 6. Configuración

Dos nociones distintas de "global", deliberadamente separadas:

| Concepto | Ruta | Motivo |
| --- | --- | --- |
| Configuración de usuario | `%USERPROFILE%\.flowmarshal\config.yaml` | El usuario la edita a mano y espera encontrarla junto a sus otros dotfiles. |
| Estado y datos locales | `%LOCALAPPDATA%\FlowMarshal` (vía `platformdirs`) | Tareas, eventos, checkpoints, worktrees y logs son datos de máquina, no ajustes. |

Overrides por entorno, mediante `pydantic-settings`:

| Variable | Efecto |
| --- | --- |
| `FLOWMARSHAL_HOME` | Sustituye el directorio de configuración global. |
| `FLOWMARSHAL_CONFIG_FILE` | Sustituye la ruta completa del `config.yaml`. |
| `FLOWMARSHAL_STORAGE_ROOT` | Sustituye la raíz de datos. |

`FLOWMARSHAL_HOME` y `FLOWMARSHAL_STORAGE_ROOT` son también lo que mantiene la
suite de pruebas fuera de la máquina real del desarrollador.

`FLOWMARSHAL_STORAGE_ROOT` es **necesario**, no una comodidad: en Windows,
`platformdirs` resuelve la carpeta de datos locales a través de la API Win32 y
no lee `%LOCALAPPDATA%`, así que cambiar esa variable no redirige nada. Se
descubrió cuando la suite escribió tareas reales en el `%LOCALAPPDATA%` del
desarrollador.

---

## 7. Estrategia de pruebas

| Nivel | Qué usa | Qué comprueba |
| --- | --- | --- |
| Unitario | `FakeProcessRunner`, resolutor inyectado | Lógica: adaptadores, Git, configuración, diagnóstico |
| Proceso | Intérprete de Python real | Timeout, cancelación, códigos de salida, `.cmd`, codificación |
| Event store | Directorios temporales | Secuencias, durabilidad, concurrencia, corrupción |
| Proyección | Eventos construidos a mano | Transiciones válidas e imposibles, determinismo |
| Rutas | Directorios temporales, junctions | Lista blanca, fingerprints, longitud, reparse points |
| Planificación | Modelos construidos a mano | Grafo, solapamiento de rutas, severidades, digests |
| Contexto | Repositorios temporales reales | Lista blanca de lectura, `.env` nunca leído, recortes |
| Capacidades | Textos de ayuda como fixture | Detección por versión/ayuda, CLI ausente, config vs sonda |
| Invocaciones | Adaptadores reales, SO falso | argv exacto, ningún flag prohibido, prompt por stdin |
| Parsers | Fixtures JSONL sintéticos | Campos desconocidos, stream truncado, error no fatal |
| Ejecución | `FakeProcessRunner` con guion | Éxito, cuota, timeout, cancelación, logs, sesión |
| Concurrencia | Procesos falsos con retardo | `max_parallel`, DAG, Ctrl+C, reconciliación |
| Lease | Un intérprete Python aparte | Segundo escritor rechazado, lectores permitidos |
| Worktrees | Repositorios temporales reales | Aislamiento, commit base, compensación, retirada, reconciliación |
| Integración Git | Repositorios temporales reales | Rama, HEAD desprendido, sin commits, evidencia de checkpoint |
| CLI | `typer.testing.CliRunner` | Códigos de salida y salida por consola |

Invariantes de la suite:

- **Ninguna prueba invoca `claude`, `codex`, `agent` ni `agy`.** Los adaptadores
  reciben un resolutor de ejecutables inyectado, de modo que el resultado no
  depende de lo que el desarrollador tenga instalado. En los tests de tareas, el
  resolutor devuelve siempre `None`, así que los adaptadores reales ni siquiera
  se pueden resolver. Desde la fase 5 los tests de CLI, que sí atraviesan el
  composition root real y leen el PATH real, apuntan además cada agente a un
  ejecutable imposible mediante un `project.yaml` de prueba: la garantía no puede
  depender de que la máquina del desarrollador no tenga `claude` instalado.
- Las salidas de proveedor usadas en las pruebas son **sintéticas y saneadas**
  (`tests/fixtures/agents/README.md`): identificadores de sesión evidentes,
  rutas inventadas y ningún dato personal.
- **Ninguna prueba toca el `%USERPROFILE%` ni el `%LOCALAPPDATA%` reales**,
  gracias a dos fixtures `autouse` que redirigen `FLOWMARSHAL_HOME` y
  `FLOWMARSHAL_STORAGE_ROOT`.
- **Reloj e ids son deterministas**: `FixedClock` y `SequentialIdGenerator`
  permiten afirmar ids exactos en lugar de comparar patrones.
- Las pruebas de CLI de fase 1 vacían el `PATH`, lo que además ejercita el caso
  "no hay nada instalado" que `doctor` existe para manejar.
- Las pruebas de Git real se omiten automáticamente si `git` no está presente.
- Un relevo necesita dos agentes: `FakeAgentAdapter` acepta un `agent_id`, así
  que puede hacerse pasar por `codex` sin lanzar ningún CLI.

La prueba de concurrencia del event store lanza **50 corrutinas × 20 eventos** y
exige exactamente 1.000 eventos, todas las líneas JSON válidas y las secuencias
1..1000 sin duplicados, sin depender del orden de planificación.

---

## 8. Lo que aún no existe

Ninguna de estas piezas está esbozada en el código. Se añadirán cuando les
toque, no como huecos vacíos:

- **Implementación con un CLI cuyo único modo de escritura sea un bypass.**
  FlowMarshal no desactiva protecciones para conseguirlo, así que ese agente no
  implementa hasta la fase 6
  ([ADR-0016](adr/0016-safe-headless-provider-policy.md)). Qué agentes caen ahí
  depende de la versión instalada en cada máquina y lo dice `agent probe`, no
  esta lista; los adaptadores de `cursor` y `antigravity` además no se han podido
  contrastar contra sus binarios.
- **Attach interactivo** a un agente en marcha, y todo lo que necesita un PTY.
- Fusión de ramas y detección de conflictos. El workspace de integración se
  prepara vacío; `commit`, `merge` y `detect_conflicts` llegan en la fase 7.
- Motor de verificación. El **modelo** `VerificationSuite` existe porque `init`
  genera el archivo, y `VerificationEvidence` está en cada checkpoint, siempre
  vacía, para que el formato no cambie cuando la fase 7 lo rellene.
- Gestor de integración de ramas.
- Host PTY .NET → [`pty-host.md`](pty-host.md).
- Seguridad multiproceso al escribir el log → [ADR-0006](adr/0006-event-log-and-state-projection.md).
- Arranque automático del destino de un relevo. Queda `READY` y decide el usuario.
- Captura del **contenido** de archivos sin seguimiento de Git → [`checkpoint-format.md`](checkpoint-format.md).

---

## 9. ADRs

| ADR | Decisión |
| --- | --- |
| [0001](adr/0001-python-cli.md) | Python 3.13 + uv + Typer como núcleo |
| [0002](adr/0002-use-native-git.md) | Git CLI nativa en lugar de GitPython |
| [0003](adr/0003-worktree-isolation.md) | Aislamiento mediante Git worktrees |
| [0004](adr/0004-asyncio-process-supervisor.md) | Supervisor de procesos sobre asyncio |
| [0005](adr/0005-dotnet-conpty-host.md) | Host PTY en .NET sobre ConPTY |
| [0006](adr/0006-event-log-and-state-projection.md) | `events.jsonl` canónico, `state.yaml` proyección |
| [0007](adr/0007-executable-agent-adapter.md) | `AgentAdapter` vs `ExecutableAgentAdapter` |
| [0008](adr/0008-git-worktrees-as-isolation-boundary.md) | Worktrees como frontera de aislamiento |
| [0009](adr/0009-assignment-and-workspace-lifecycles.md) | Asignación y workspace, ciclos distintos |
| [0010](adr/0010-immutable-plan-revisions.md) | Revisiones de plan inmutables y verificables |
| [0011](adr/0011-plan-approval-as-aggregate-event.md) | La aprobación es un único evento agregado |
| [0012](adr/0012-planning-agent-adapter.md) | Planificar es una capacidad aparte |
| [0013](adr/0013-runtime-agent-capability-probing.md) | Las capacidades se observan, no se presuponen |
| [0014](adr/0014-managed-agent-execution.md) | Asignación vs ejecución, y el supervisor |
| [0015](adr/0015-single-writer-task-lease.md) | Un solo escritor por tarea, entre procesos |
| [0016](adr/0016-safe-headless-provider-policy.md) | Antes `INTERACTIVE_REQUIRED` que bajar defensas |
