# Backlog

Las fases 1 a 5 están completadas. Este documento describe las siguientes, en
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

## Fase 3 — Git worktrees (COMPLETADA)

Comandos `task assign`, `workspace prepare`, `prepare-integration`, `list`,
`show`, `remove` y `reconcile`. Ciclo de vida explícito
`ASSIGNMENT_CREATED → WORKSPACE_PREPARED → ASSIGNMENT_STARTED`. Cada línea de
trabajo obtiene rama y worktree propios desde el `base_commit` registrado; un
relevo reutiliza el mismo worktree. Retirada conservadora con lista blanca de
rutas, compensación ante fallo parcial, y reconciliación entre eventos,
metadatos y `git worktree list`.

Detalle: [`workspace-lifecycle.md`](workspace-lifecycle.md),
[`worktree-safety.md`](worktree-safety.md),
[ADR-0008](adr/0008-git-worktrees-as-isolation-boundary.md),
[ADR-0009](adr/0009-assignment-and-workspace-lifecycles.md).

**Diferencias respecto a lo previsto**

- La ruta prevista en el ADR-0003
  (`worktrees\<task-id>\<agente>`) resultó demasiado larga para Windows y se
  sustituyó por `w\<repo-hash>\<task-short>\<workspace-short>`.
- Las ramas se nombran por **workspace**, no por agente: varias asignaciones
  consecutivas comparten una durante los relevos.
- `commit`, `merge` y `detect_conflicts` se aplazan a la fase 7: sin un comando
  de integración serían primitivas sin consumidor.

**Aplazado, con decisión tomada**

- Fusión de ramas y detección de conflictos → fase 7.
- Reasignación automática de un worktree movido con `git worktree move`: se
  detecta, se informa, y la resolución es manual.
- Eliminación forzada de ramas: no implementada a propósito.

---

## Fase 4 — Planificación y reparto (COMPLETADA)

Comandos `plan generate/import/list/show/validate/revise/regenerate/approve/
reject/graph`, `task assignments` y `task complete-assignment`. Contratos
`PlanningAgentAdapter` y `PlanRepository`, más el paquete puro
`flowmarshal.planning` (grafo, validación, serialización canónica).

Un plan es una propuesta: nada se materializa hasta aprobar una revisión
concreta, y aprobar emite **un único evento** con todas las asignaciones ya
identificadas. Las revisiones son inmutables y su digest es SHA-256 de los bytes
en disco. La preparación de una asignación se **deriva** de sus dependencias, no
se guarda.

Detalle: [`planning-lifecycle.md`](planning-lifecycle.md),
[`plan-schema.md`](plan-schema.md),
[`path-ownership.md`](path-ownership.md),
[`planning-context.md`](planning-context.md),
[ADR-0010](adr/0010-immutable-plan-revisions.md),
[ADR-0011](adr/0011-plan-approval-as-aggregate-event.md),
[ADR-0012](adr/0012-planning-agent-adapter.md).

**Diferencias respecto a lo previsto**

- El comando no es `flowmarshal plan <task>` sino un subcomando completo
  (`plan generate`, `plan revise`, `plan approve`…): un plan tiene ciclo de vida
  propio y meterlo en un solo verbo lo habría escondido.
- El menú interactivo `[A] Aprobar / [E] Editar / [R] Regenerar / [C] Cancelar`
  se sustituyó por comandos separados. Un menú no es guionizable, no deja
  historial y no permite nombrar la revisión que se aprueba, que es justo la
  garantía que hacía falta.
- `Planner` y `PlanValidator` acabaron siendo `PlanningAgentAdapter` (un tercer
  contrato de agente) y un `PlanValidator` de checkers independientes con tres
  severidades.
- El reparto por roles no es una heurística que decida FlowMarshal: es un aviso
  (`MORE_IMPLEMENTERS_THAN_INDEPENDENT_SCOPES`, `TOO_MANY_AGENTS_FOR_THE_WORK`)
  y quien decide es la persona.

**Aplazado, con decisión tomada**

- Planificación con agentes reales → fase 5. El contrato existe; solo `fake` lo
  implementa, y su propuesta por defecto es una asignación que hace todo.
- Extracción de salida estructurada de cada CLI → fase 5, con fixtures de salida
  real capturada. Sigue siendo el punto más frágil del producto.
- Ejecución paralela de los niveles que el plan declara paralelizables → fase 5.
- Ejecución de los checks de verificación → fase 7. La fase 4 solo comprueba que
  los nombres existan.
- `task complete-assignment` está limitado al agente `fake` a propósito: desde la
  fase 5, terminar lo decide la verificación, no una afirmación.

---

## Fase 5 — Ejecución multiagente gestionada (COMPLETADA)

Comandos `run`, `execution list/show/reconcile`, `task accept-assignment`,
`task continue-assignment`, y `agent probe` ampliado con la matriz de
capacidades. Contratos `ManagedAgentAdapter`, `AgentInvocationBuilder`,
`AgentStreamParser`, `ExecutionRepository` y `TaskLeaseManager`.

Las capacidades se **observan** de `--version` y `--help` en vez de declararse;
una asignación y una ejecución pasan a ser entidades distintas; el supervisor
lanza, vigila, clasifica y registra; y un exit 0 deja la asignación esperando a
una persona, no completada.

Detalle: [`managed-execution.md`](managed-execution.md),
[`agent-capabilities.md`](agent-capabilities.md),
[`execution-lifecycle.md`](execution-lifecycle.md),
[`provider-safety.md`](provider-safety.md),
[ADR-0013](adr/0013-runtime-agent-capability-probing.md),
[ADR-0014](adr/0014-managed-agent-execution.md),
[ADR-0015](adr/0015-single-writer-task-lease.md),
[ADR-0016](adr/0016-safe-headless-provider-policy.md).

**Diferencias respecto a lo previsto**

- **Que los cuatro proveedores participen no es una propiedad de FlowMarshal,
  sino de cada máquina.** Lo que un agente puede hacer sale del sondeo de la CLI
  instalada (ADR-0013): sin instalar es `UNAVAILABLE` y no hace nada; instalado,
  ofrece lo que su versión documente. Y para *escribir* hace falta además un modo
  acotado al workspace, porque FlowMarshal no desactiva protecciones para
  conseguirlo (ADR-0016). Se validó contra dos CLIs reales instalados durante la
  fase; los adaptadores de `cursor` y `antigravity` no se han podido contrastar
  con sus binarios y su detección es declarativa.
- La detección de cuota no vive en un `quota_detection` global, sino en las
  evidencias que declara cada adaptador, ampliables por configuración.
- El planificador usa `asyncio.wait(FIRST_COMPLETED)` en vez de `TaskGroup`:
  hace falta rellenar el hueco en cuanto uno acaba, no esperar a todos.
- Se añadió un **lease entre procesos** que no estaba previsto: un `run` largo
  y un `status` en otra terminal son el caso normal, y dos escritores
  corromperían el log (ADR-0015).
- Se añadió **aceptación humana** (`task accept-assignment`) como sustituto
  provisional de la verificación de la fase 7.

**Aplazado, con decisión tomada**

- Implementación con un proveedor cuyo único modo de escritura sea un bypass, o
  que exija terminal → fase 6.
- `--follow` y attach a un agente vivo → fase 6.
- Verificación automática, que sustituirá a la aceptación humana → fase 7.
- Handoff automático por cuota: sigue desactivado a propósito; FlowMarshal
  sugiere el comando y decide la persona.
- Aislar a los agentes en un contenedor, que sería la respuesta correcta a
  largo plazo al problema que ADR-0016 resuelve diciendo que no.

**Riesgos confirmados**

- La detección depende del texto de ayuda, que no es una API. Un cambio de
  redacción degrada una capacidad a `UNSUPPORTED`: conservador, no peligroso.
- La contrapresión de logs se resolvió con un tope por stream y un marcador de
  truncado explícito.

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
| 7 | Locking multiproceso de `events.jsonl` (¿`msvcrt.locking`, SQLite, supervisor único?) | Fase 5 |
| 8 | Snapshot de proyección si un log llega a cientos de miles de eventos | Cuando se note |
| 10 | Estrategia ante bloqueos de archivo en Windows si un agente sigue vivo dentro del worktree | Fase 5 |
| 11 | Si conviene compartir caché de build entre worktrees (`node_modules`, `target/`) | Fase 7 |
| 12 | Cómo recuperar un worktree movido con `git worktree move` sin adivinar | Cuando aparezca |

**Resueltas en la fase 2**

| Decisión | Resultado |
| --- | --- |
| Append atómico en `events.jsonl` | `asyncio.Lock` por tarea + `flush` + `fsync`, con garantía declarada de un solo proceso y detección de corrupción. ADR-0006 |
| Dónde poner `start()`/`cancel()` en los adaptadores | Contrato separado `ExecutableAgentAdapter`, en vez de `NotImplementedError`. ADR-0007 |
| Si un relevo al mismo agente es válido | Sí: es el caso de reinicio por límite de cuota. Lo que no puede repetirse es la asignación |
| Cómo aislar la raíz de datos en los tests | `FLOWMARSHAL_STORAGE_ROOT`, porque `platformdirs` en Windows ignora `%LOCALAPPDATA%` |

**Resueltas en la fase 3**

| Decisión | Resultado |
| --- | --- |
| Política de rutas largas de Windows | Raíz `w\<repo-hash>\<task-short>\<ws-short>`, umbral configurable de 200 caracteres, sin presuponer `LongPathsEnabled`. ADR-0008 |
| Si un relevo se lleva archivos sin seguimiento a otro workspace | No hace falta: el relevo **reutiliza** el worktree, así que nada se mueve. ADR-0009 |
| Si un relevo crea rama y worktree nuevos | No. Un relevo es otra sesión sobre la misma línea de trabajo |
| Qué es autoridad sobre la existencia de un worktree | Git. Los eventos son intención; `state.yaml` proyección. ADR-0008 |
| Cómo evitar que un título de tarea acabe en un nombre de rama | Las ramas se derivan solo de identificadores, mediante `BranchNamePolicy` |
