# Ciclo de vida de una tarea

Cómo nace, avanza y se transfiere una tarea en FlowMarshal. Refleja lo
implementado en las **fases 2 a 4**; lo que falta está marcado como tal.

El aislamiento —ramas, worktrees y su retirada— tiene documento propio:
[`workspace-lifecycle.md`](workspace-lifecycle.md). El reparto entre varios
agentes, también: [`planning-lifecycle.md`](planning-lifecycle.md).

Decisiones de fondo: [ADR-0006](adr/0006-event-log-and-state-projection.md),
[ADR-0007](adr/0007-executable-agent-adapter.md),
[ADR-0008](adr/0008-git-worktrees-as-isolation-boundary.md),
[ADR-0009](adr/0009-assignment-and-workspace-lifecycles.md) y
[ADR-0011](adr/0011-plan-approval-as-aggregate-event.md).

---

## 1. El flujo completo

```text
flowmarshal task create "..."
        │  TASK_CREATED
        ▼
   tarea CREATED
        │
flowmarshal task assign <id> --agent fake
        │  ASSIGNMENT_CREATED
        ▼
   asignación PENDING                      sin worktree, sin agente
        │
flowmarshal workspace prepare <id> --assignment <asg>
        │  WORKSPACE_PREPARED
        ▼
   asignación READY                        rama y worktree propios
        │
flowmarshal task start <id> --assignment <asg>
        │  TASK_STATUS_CHANGED (CREATED -> ACTIVE, solo la primera vez)
        │  ASSIGNMENT_STARTED
        ▼
   tarea ACTIVE, asignación RUNNING        el agente trabaja en su worktree
        │
flowmarshal checkpoint create <id> --assignment <asg>
        │  CHECKPOINT_CREATED
        ▼
   evidencia Git del worktree + contribución del agente
        │
flowmarshal handoff <id> --from-assignment <asg> --to-agent <otro>
        │  CHECKPOINT_CREATED
        │  HANDOFF_COMPLETED
        ▼
   origen HANDED_OFF, destino READY        mismo worktree, misma rama
```

Los tres primeros pasos tienen un atajo, conservado de la fase 2:

```powershell
flowmarshal task start <id> --agent fake
```

`--agent` y `--assignment` no se pueden combinar.

### Con un plan por medio

Desde la fase 4, `task assign` deja de ser la única forma de crear asignaciones:
aprobar un plan crea todas las suyas de golpe, con sus dependencias, sus ámbitos
de ruta y sus criterios de aceptación.

```text
flowmarshal plan generate <id>            PLAN_PROPOSED      no materializa nada
flowmarshal plan approve  <id> --plan <p> --revision N --yes
        │  PLAN_APPROVED
        ▼
   N asignaciones PENDING                 con depends_on entre ellas
```

A partir de ahí el flujo es el mismo —`workspace prepare`, `task start`— salvo
que una asignación con dependencias sin cumplir **no arranca**:
`task start` la rechaza y `task assignments` explica qué falta.

En cualquier momento:

```powershell
flowmarshal status <id>                      # estado operativo
flowmarshal task show <id>                   # contrato + estado
flowmarshal logs <id>                        # historial canónico
flowmarshal task rebuild-state <id> --check  # ¿la caché coincide?
```

---

## 2. Tres documentos por tarea

| Archivo | Qué es | Mutable |
| --- | --- | --- |
| `task.yaml` | El contrato que escribió el usuario | **No**, inmutable tras crearse |
| `events.jsonl` | El historial canónico | Solo se añade |
| `state.yaml` | Proyección de los eventos | Sí, se reemplaza atómicamente |

La regla que lo gobierna todo: **nada imprescindible vive solo en
`state.yaml`**. Si desaparece, se regenera desde el log.

```text
%LOCALAPPDATA%\FlowMarshal\
└── tasks\
    └── FM-20260806-A1B2C3D4\
        ├── task.yaml
        ├── state.yaml
        ├── events.jsonl
        ├── checkpoints\
        │   └── CP-XXXXXXXX\
        │       ├── checkpoint.yaml
        │       ├── working.patch
        │       └── staged.patch
        ├── plans\
        │   └── PLAN-XXXXXXXX\
        │       ├── plan.yaml            resumen regenerable
        │       └── revisions\
        │           ├── 0001.yaml        inmutable
        │           └── 0001.context.yaml
        ├── runs\        (fase 5: una carpeta por proceso lanzado)
        │   └── EXEC-XXXXXXXX\
        │       ├── execution.yaml
        │       ├── result.yaml
        │       ├── stdout.log
        │       ├── stderr.log
        │       └── events.jsonl
        ├── workspaces\  (fase 3: copia legible de cada worktree)
        ├── task.lock    (fase 5: lease de un solo escritor)
        ├── logs\
        └── prompts\     (el briefing entregado a cada ejecución)
```

`FLOWMARSHAL_STORAGE_ROOT` cambia esa raíz.

---

## 3. Identificadores

| Tipo | Forma | Ejemplo |
| --- | --- | --- |
| Tarea | `FM-YYYYMMDD-XXXXXXXX` | `FM-20260806-A1B2C3D4` |
| Asignación | `ASG-XXXXXXXX` | `ASG-7K3MQ9WZ` |
| Checkpoint | `CP-XXXXXXXX` | `CP-2VBN8HTR` |
| Ejecución | `EXEC-XXXXXXXX` | `EXEC-QW4ZP1LM` (antes `EXE-`, aún legible) |
| Workspace | `WS-XXXXXXXX` | `WS-J5P4V136` |
| Plan | `PLAN-XXXXXXXX` | `PLAN-7QK3M2XA` |

El sufijo son 8 símbolos de un alfabeto base32 sin `I`, `L`, `O` ni `U`, para
que un id se pueda leer en voz alta o reteclear sin ambigüedad. Son **aleatorios,
no un contador**: un contador global necesitaría un archivo compartido con lock y
seguiría teniendo carreras entre dos procesos FlowMarshal.

Los ids se convierten en nombres de directorio, así que se validan con una
expresión regular antes de tocar una ruta. Eso es lo que impide que un id
manipulado escape de la raíz de almacenamiento.

---

## 4. Estados

### Tarea

| Estado | Significado |
| --- | --- |
| `CREATED` | Existe el contrato, aún no se ha arrancado nada |
| `ACTIVE` | Al menos una asignación ha arrancado |
| `COMPLETED` / `FAILED` / `CANCELLED` | Terminales (fase 7) |

### Asignación

| Estado | Significado |
| --- | --- |
| `PENDING` | Declarada, todavía sin worktree. Aquí nacen las asignaciones de un plan aprobado |
| `READY` | Tiene rama y worktree; se puede arrancar. Aquí aterriza el destino de un relevo |
| `RUNNING` | Hay una ejecución en curso, dentro del worktree |
| `WAITING_FOR_USER` | Bloqueada esperando una decisión humana |
| `BLOCKED` / `BLOCKED_QUOTA` | Bloqueada; la segunda, por límite de uso (fase 5) |
| `COMPLETED` | Terminó su trabajo. **Nunca** lo pone un relevo |
| `HANDED_OFF` | Su trabajo se transfirió a otra asignación |
| `FAILED` / `CANCELLED` | Terminales |

Terminales: `COMPLETED`, `FAILED`, `HANDED_OFF`, `CANCELLED`. Desde ellos no hay
transición posible, y por tanto tampoco relevo.

### Preparación (readiness), que no es un estado

Si una asignación puede arrancar **no se guarda**: se calcula a partir del estado
actual de sus dependencias, porque una respuesta cacheada se quedaría obsoleta en
cuanto una dependencia se moviera. `task assignments` la muestra en su propia
columna, y solo `COMPLETED` satisface una dependencia — `HANDED_OFF` significa
que el trabajo cambió de manos, no que esté hecho. Ver
[`planning-lifecycle.md`](planning-lifecycle.md).

---

## 5. Eventos

| Evento | Cuándo | Payload |
| --- | --- | --- |
| `TASK_CREATED` | Siempre secuencia 1 | título, repositorio, rama y commit base, criterios, restricciones |
| `TASK_STATUS_CHANGED` | Transición explícita de la tarea | anterior, actual, motivo |
| `ASSIGNMENT_CREATED` | Se declara una asignación | asignación, agente, predecesora, workspace |
| `WORKSPACE_PREPARED` | Se crea y verifica un worktree | workspace, tipo, asignación, repositorio, ruta, rama, commit base, HEAD, verificado |
| `ASSIGNMENT_STARTED` | Un agente arranca | asignación, agente, ejecución, workspace |
| `CHECKPOINT_CREATED` | Se persiste un checkpoint | checkpoint, asignación, agente, rama, HEAD, sucio, nº de archivos |
| `WORKSPACE_REMOVED` | Se retira un worktree | workspace, ruta anterior, rama, si se borró, si fue forzado, estado previo, motivo |
| `HANDOFF_COMPLETED` | Se transfiere una asignación | origen, su estado final, destino, agente destino, checkpoint, workspace, motivo |
| `PLAN_PROPOSED` | Se registra la revisión 1 de un plan | plan, revisión, coordinador, candidatos, digest, ruta del artefacto, nº de asignaciones, errores y avisos, origen |
| `PLAN_REVISED` | Llega una revisión nueva | plan, revisión anterior y nueva, digest, ruta, nº de asignaciones, errores y avisos, motivo, origen |
| `PLAN_APPROVED` | Se aprueba una revisión | plan, revisión, digest, modo, **todas** las asignaciones ya con id, orden de integración, checks, avisos aceptados |
| `PLAN_REJECTED` | Se descarta un plan | plan, revisión que se estaba viendo, motivo |
| `ASSIGNMENT_COMPLETED` | Una asignación termina | asignación, agente, resumen, checkpoint (si lo hay) |
| `AGENT_EXECUTION_STARTED` | Se lanza un proceso de agente | ejecución, asignación, agente, workspace, disparador, perfil de invocación, nivel de seguridad, modelo, PID |
| `AGENT_EXECUTION_FINISHED` | El proceso termina | ejecución, estado, resultado, código de salida, duración, sesión, resumen, violaciones de alcance |
| `AGENT_EXECUTION_BLOCKED` | Hace falta una persona | ejecución, resultado, detalle, comando sugerido |

Estructura común:

```json
{"schema_version":1,"sequence":3,"event_id":"…","task_id":"FM-…",
 "occurred_at":"2026-08-06T11:00:00Z","actor":{"type":"USER","id":"local-user"},
 "event_type":"ASSIGNMENT_STARTED","payload":{…}}
```

`actor.id` es la constante `local-user`, no el nombre del usuario del sistema:
el log es evidencia técnica, no un registro de personas.

### Por qué `TASK_STATUS_CHANGED` va antes que `ASSIGNMENT_STARTED`

El proyector **rechaza** un `ASSIGNMENT_STARTED` sobre una tarea que no está
`ACTIVE`. Eso convierte el cambio de estado en un evento con carga, no
decorativo, y fija el orden: primero la tarea pasa a `ACTIVE`, luego arranca la
asignación. Solo se emite una vez por tarea.

### Por qué el relevo es un único evento

`HANDOFF_COMPLETED` lleva las dos partes. Si fuesen dos eventos, un fallo entre
medias dejaría la proyección con un origen relevado hacia un destino
inexistente. Con uno solo, ese estado no se puede observar.

Vale lo mismo, y con más motivo, para `PLAN_APPROVED`: lleva **todas** las
asignaciones del plan con sus identificadores ya resueltos, de modo que no existe
ningún log en el que medio plan esté aprobado
([ADR-0011](adr/0011-plan-approval-as-aggregate-event.md)).

---

## 6. El relevo en detalle

```text
asignación origen (RUNNING, WAITING_FOR_USER, BLOCKED…)
        │
        │  1. validar: existe, pertenece a la tarea, es transferible
        │  2. validar: el agente destino existe y es ejecutable
        │  3. capturar checkpoint  ← si falla, aquí se acaba todo
        │  4. escribir el briefing del agente entrante
        │  5. anexar HANDOFF_COMPLETED
        ▼
origen HANDED_OFF   +   destino READY
```

Reglas:

- **Un relevo no completa nada.** El origen queda `HANDED_OFF`, nunca
  `COMPLETED`: no terminó el trabajo, lo pasó.
- **Un relevo reutiliza el workspace.** No crea rama ni worktree nuevos: la
  asignación entrante hereda el directorio, la rama y todos los cambios sin
  confirmar que ya hubiera dentro.
- **Si el checkpoint falla, no hay relevo.** No se anexa ningún evento y el
  origen sigue como estaba.
- **El destino no arranca solo.** Queda `READY` y decide el usuario. El arranque
  automático llega con la ejecución gestionada de la fase 5.
- **El destino guarda su procedencia**: asignación predecesora, agente anterior,
  checkpoint de origen y motivo.
- **Relevar al mismo agente está permitido.** Es el caso de reinicio por límite
  de uso descrito en la guía del producto: una sesión nueva del mismo CLI
  continúa desde el checkpoint. Lo que no puede repetirse es la asignación, no
  el agente.

### El briefing

Cada ejecución recibe un Markdown que se guarda en `prompts/`. En un relevo
incluye además la sección *Handover* con el estado de Git, lo que el agente
anterior dijo haber hecho y esta instrucción, literal de la guía del producto:

```text
Do not assume the previous agent's conclusions are correct.
Inspect the code, the diff and the test results.
Keep the changes that are valid.
Fix anything left incomplete.
```

---

## 7. Reconstruir el estado

```powershell
flowmarshal task rebuild-state <id>          # reproyecta y reemplaza state.yaml
flowmarshal task rebuild-state <id> --check  # informa sin escribir; sale 1 si difiere
```

`--check` no escribe nada y devuelve un código distinto de cero cuando la caché
ha derivado, lo que lo hace usable desde un script.

`status` y `task show` también avisan cuando detectan deriva, y muestran siempre
los valores **proyectados**, porque el log manda.

---

## 8. Lo que la fase 2 no hace

- No ejecuta `claude`, `codex`, `agent` ni `agy`. Solo el agente `fake`.
- No arranca automáticamente el destino de un relevo.
- No planifica ni reparte una tarea entre varios agentes.
- No fusiona ramas ni resuelve conflictos.
- No ejecuta verificaciones. `VerificationEvidence` existe y siempre está vacía.
- No captura el **contenido** de los archivos sin seguimiento de Git, solo sus
  rutas. Un relevo continúa en el mismo worktree, así que no hace falta.
- No hay seguridad entre procesos al escribir el log. Ver ADR-0006.
