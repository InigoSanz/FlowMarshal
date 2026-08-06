# Backlog

Las fases 1 y 2 están completadas. Este documento describe las siguientes, en
orden de dependencia. Cada fase indica qué entrega, qué contratos nuevos
introduce y cuándo se considera terminada.

**Regla transversal:** ninguna fase se da por terminada sin `uv run pytest`,
`uv run ruff check .`, `uv run ruff format --check .` y `uv run mypy src` en
verde.

---

## Fase 1 — Base CLI (COMPLETADA)

Comandos `--version`, `doctor`, `init`, `config show`, `agent list`,
`agent probe`. Abstracciones `ProcessRunner`, `AgentAdapter`,
`ConfigurationLoader`, `GitClient`, `DiagnosticCheck`. Cinco adaptadores.
Suite de pruebas sin invocar CLIs reales.

---

## Fase 2 — Tareas y checkpoints (COMPLETADA)

Comandos `task create/list/show/start/rebuild-state`, `status`, `logs`,
`checkpoint create`, `handoff`. Contratos `EventStore`, `TaskRepository`,
`CheckpointRepository`, `TaskProjector`, `Clock`, `IdGenerator` y
`ExecutableAgentAdapter`. Historial append-only con secuencia y `fsync`,
proyección reconstruible, checkpoints con evidencia Git real y relevo manual
entre agentes falsos.

Detalle: [`task-lifecycle.md`](task-lifecycle.md),
[`checkpoint-format.md`](checkpoint-format.md),
[ADR-0006](adr/0006-event-log-and-state-projection.md),
[ADR-0007](adr/0007-executable-agent-adapter.md).

**Aplazado a fases posteriores**, con decisión tomada y documentada:

- Ejecución de los CLI reales → fase 5.
- Arranque automático del destino de un relevo → fase 5.
- Seguridad multiproceso al escribir el log → estrategia en ADR-0006.
- Captura del contenido de archivos sin seguimiento → fase 3 (worktrees).

---

## Fase 3 — Git worktrees

Aislamiento real entre agentes.

**Entrega**

```powershell
flowmarshal workspace create DEV-20260806-001 --agent codex
flowmarshal workspace list
flowmarshal workspace remove DEV-20260806-001 --agent codex
```

**Amplía `GitClient`**: `create_branch`, `add_worktree`, `remove_worktree`,
`list_worktrees`, `diff`, `commit`, `merge`, `detect_conflicts`.

**Convenciones**

- Ramas: `flowmarshal/<task-id>/<agente>` y `flowmarshal/<task-id>/integration`.
- Worktrees: `%LOCALAPPDATA%\FlowMarshal\worktrees\<task-id>\<agente>`, siempre
  **fuera** del repositorio principal.

**Terminada cuando**

- Dos worktrees coexisten sin tocar el checkout principal.
- La limpieza valida la ruta antes de borrar y rechaza cualquier ruta fuera del
  área gestionada.
- Funciona con un remote Git genérico (servidor propio, Gitea, GitHub, GitLab).
- Hay pruebas con repositorios temporales, incluidas rutas con espacios.

**Riesgos**

- Borrado de worktrees: es la operación más destructiva del producto. Requiere
  validación de ruta en lista blanca y pruebas explícitas del caso negativo.
- Bloqueos de archivo en Windows si un agente sigue vivo dentro del worktree.
- Longitud máxima de ruta: `<worktree>\<repo profundo>` puede superar 260
  caracteres. Comprobar la política de rutas largas del equipo.

---

## Fase 4 — Planificación y reparto

**Entrega**

```powershell
flowmarshal plan DEV-20260806-001 --coordinator claude --agents all
```

**Contratos nuevos**

- `Planner`: pide un plan estructurado (JSON/YAML) a un agente coordinador.
- `PlanValidator`: comprueba que no haya dependencias circulares, que cada
  subtarea tenga un resultado concreto, que existan criterios de aceptación y
  estrategia de integración y pruebas.

**Regla no negociable**: el plan **nunca** se aplica directamente. Se valida con
Pydantic y se muestra al usuario con `[A] Aprobar`, `[E] Editar`,
`[R] Regenerar`, `[C] Cancelar`.

**Reparto inteligente**: una tarea pequeña no se divide entre cuatro
implementadores. Cuando el usuario pide `--agents all` sobre algo pequeño,
FlowMarshal propone roles distintos (implementación, revisión funcional, revisión
de código, pruebas) en lugar de cuatro ramas de código.

**Terminada cuando**

- Un plan inválido se rechaza con un mensaje accionable.
- El usuario puede editar la propuesta antes de aprobarla.
- La asignación de rutas evita que dos agentes toquen los mismos archivos sin
  aprobación explícita.

**Riesgo**: la salida estructurada de cada CLI es el punto más frágil del
producto. Cada adaptador necesita su propia extracción y una prueba con salida
capturada real y almacenada como fixture.

---

## Fase 5 — Ejecución multiagente gestionada

**Entrega**

```powershell
flowmarshal run DEV-20260806-001
flowmarshal handoff codex claude
```

**Trabajo**

- Ejecución paralela con `asyncio.TaskGroup` y límite de concurrencia.
- Streaming de logs por agente.
- Cancelación global que termina todos los árboles de procesos.
- Detección de límite de uso por patrones configurables
  (`quota_detection.stdout_patterns`, etc.) → estado `BLOCKED_QUOTA`.
- Selección de modelo configurable, con advertencia si el CLI no la soporta.
- Aquí se **confirman contra los CLI reales** las `AgentCapabilities` que la
  fase 1 declaró; hasta entonces son valores declarados, no verificados.

**Terminada cuando**

- Dos agentes trabajan a la vez sobre worktrees distintos.
- Los cuatro participan cuando el usuario lo pide.
- `Ctrl+C` no deja procesos huérfanos.
- El relevo transfiere tarea, asignación, checkpoint, diff y errores.
- `auto_handoff_on_quota` sigue desactivado por defecto.

**Riesgos**

- Los CLI de agente pueden requerir TTY incluso en modo no interactivo. Si
  ocurre, esta fase depende parcialmente de la fase 6.
- Contrapresión de logs: un agente verboso puede llenar memoria si no se
  aplica límite de buffer.

---

## Fase 6 — PTY interactivo

Ver [`pty-host.md`](pty-host.md) y [`adr/0005`](adr/0005-dotnet-conpty-host.md).

**Entrega**

```powershell
flowmarshal attach codex
```

**Trabajo**

1. Modo interactivo heredando la terminal (sin PTY), como paso previo barato.
2. Proyecto `src-dotnet/FlowMarshal.PtyHost` con ConPTY.
3. Transporte por named pipe local, protocolo versionado.
4. Resize, cancelación, terminación del árbol.
5. Pruebas con un programa de consola falso, sin invocar agentes reales.

**Terminada cuando**

- Una sesión interactiva de `claude` funciona a través del host.
- El resize de la ventana llega al proceso hijo.
- Cerrar FlowMarshal no deja procesos vivos.
- El host se puede compilar por separado y **no entra en el build de Python**.

**Riesgos**

- Es el componente de mayor riesgo técnico del producto.
- Exige el SDK de .NET como dependencia adicional de desarrollo.
- Compatibilidad de ConPTY entre versiones de Windows.

---

## Fase 7 — Integración y verificación

**Entrega**

```powershell
flowmarshal integrate
flowmarshal verify
flowmarshal finish [--push origin]
```

**Trabajo**

- Motor que ejecuta `.flowmarshal/verification.yaml` (el modelo `VerificationSuite`
  ya existe desde la fase 1).
- Integración de las ramas de agente en la rama de integración.
- Detección de conflictos, **nunca** resolución automática sin revisión.
- Revisión independiente: quien revisa no puede ser quien implementó.
- Informe final en Markdown.

**Terminada cuando**

- Una verificación fallida impide `finish`.
- Un conflicto detiene el proceso y pide intervención.
- `finish` sin `--push` no hace push, y con `--push` lo pide explícitamente.

**Riesgo**: verificaciones de larga duración (`mvnw.cmd test`, `npm.cmd test`)
necesitan timeouts generosos y salida en streaming, no acumulada.

---

## Fase 8 — Docker Compose local

**Entrega**

```powershell
flowmarshal compose validate
flowmarshal compose build
flowmarshal compose up
flowmarshal compose down
```

**Trabajo**: validar configuración, construir imágenes, levantar el entorno,
ejecutar health checks, capturar logs, detenerlo.

Docker sigue siendo **opcional**: `doctor` ya lo trata como una herramienta más
que puede faltar, y FlowMarshal debe funcionar sin él.

**Terminada cuando**

- `docker compose config` se ejecuta como verificación estándar.
- Los health checks tienen timeout y resultado explícito.
- El entorno se detiene limpiamente aunque un contenedor falle.

---

## Fase futura — Despliegue remoto

Fuera del MVP. Posibles vías: OpenSSH de Windows, `plink.exe`, Docker Compose
remoto. Siempre con confirmación previa, health checks, rollback y registro de
la versión desplegada.

---

## Decisiones pendientes

| # | Decisión | Cuándo hace falta |
| --- | --- | --- |
| 1 | Formato exacto del protocolo del PTY host (framing, versionado) | Fase 6 |
| 2 | Momento de introducir SQLite en lugar de YAML/JSONL | Cuando haga falta consultar o medir |
| 3 | Nombre real del ejecutable de Cursor (`agent` vs `cursor-agent`) | Fase 5, verificable ya |
| 4 | Capacidades reales de cada CLI (hoy son valores declarados) | Fase 5 |
| 5 | Estrategia ante CLIs que exigen TTY en modo no interactivo | Fase 5 |
| 6 | Política de rutas largas de Windows para los worktrees | Fase 3 |
| 7 | Locking multiproceso de `events.jsonl` (¿`msvcrt.locking`, SQLite, supervisor único?) | Fase 5 |
| 8 | Snapshot de proyección si un log llega a cientos de miles de eventos | Cuando se note |
| 9 | Si un relevo debe poder llevarse archivos sin seguimiento a otro workspace | Fase 3 |

**Resueltas en la fase 2**

| Decisión | Resultado |
| --- | --- |
| Append atómico en `events.jsonl` | `asyncio.Lock` por tarea + `flush` + `fsync`, con garantía declarada de un solo proceso y detección de corrupción. ADR-0006 |
| Dónde poner `start()`/`cancel()` en los adaptadores | Contrato separado `ExecutableAgentAdapter`, en vez de `NotImplementedError`. ADR-0007 |
| Si un relevo al mismo agente es válido | Sí: es el caso de reinicio por límite de cuota. Lo que no puede repetirse es la asignación |
| Cómo aislar la raíz de datos en los tests | `FLOWMARSHAL_STORAGE_ROOT`, porque `platformdirs` en Windows ignora `%LOCALAPPDATA%` |
