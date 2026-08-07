# Ciclo de vida de un workspace

Cómo FlowMarshal crea, usa, transfiere y retira los Git worktrees aislados en los
que trabajan los agentes. Refleja lo implementado en la **fase 3**, con las
asignaciones planificadas que añadió la fase 4
([`planning-lifecycle.md`](planning-lifecycle.md)).

Decisiones de fondo:
[ADR-0008](adr/0008-git-worktrees-as-isolation-boundary.md) y
[ADR-0009](adr/0009-assignment-and-workspace-lifecycles.md).
Garantías de seguridad al borrar: [`worktree-safety.md`](worktree-safety.md).

---

## 1. Asignación y workspace no son lo mismo

| | Asignación | Workspace |
| --- | --- | --- |
| Qué es | Un agente haciendo **un turno** | Una **línea de trabajo** |
| Tiene | Un agente, una ejecución | Una rama, un worktree, cambios sin confirmar |
| Duración | Termina al completarse o relevarse | Sobrevive a varias asignaciones |
| Identificador | `ASG-XXXXXXXX` | `WS-XXXXXXXX` |

Un relevo crea una asignación nueva **dentro del mismo workspace**. Dos líneas de
trabajo independientes obtienen workspaces distintos.

Desde la fase 4, las asignaciones también pueden venir de un plan aprobado. No
cambia nada de esto: nacen `PENDING` igual que las de `task assign`, y cada una
recibe su propio workspace. Lo que sí añaden es una condición extra para
arrancar — sus dependencias — que se comprueba en `task start`, no aquí:
**preparar el worktree de una asignación bloqueada está permitido**. Adelantar la
preparación es útil; adelantar la ejecución no.

---

## 2. El flujo

```text
flowmarshal task assign <task> --agent fake
        │  ASSIGNMENT_CREATED
        ▼
   asignación PENDING          sin worktree, sin agente
        │
flowmarshal workspace prepare <task> --assignment <asg>
        │  WORKSPACE_PREPARED
        ▼
   asignación READY            rama y worktree creados y verificados
        │
flowmarshal task start <task> --assignment <asg>
        │  TASK_STATUS_CHANGED (la primera vez)
        │  ASSIGNMENT_STARTED
        ▼
   asignación RUNNING          el agente trabaja dentro del worktree
```

El atajo de la fase 2 hace los tres pasos de una vez:

```powershell
flowmarshal task start <task> --agent fake
```

`--agent` y `--assignment` no se pueden combinar.

Si la preparación falla, la asignación **se queda en `PENDING`** y el mensaje
dice cómo reintentar. Declarar el trabajo es información que no se tira.

---

## 3. Estados de un workspace

| Estado | Origen | Significado |
| --- | --- | --- |
| `PREPARING` | eventos | Se está creando |
| `READY` | eventos | Creado y verificado contra Git |
| `REMOVED` | eventos | Retirado |
| `DIRTY` | observación | Tiene cambios sin confirmar |
| `MISSING` | observación | Registrado en el log, ausente en Git |
| `ORPHANED` | observación | Presente en Git, desconocido para el log |
| `ERROR` | observación | Git no lo pudo inspeccionar |

Los tres primeros vienen del historial: son lo que FlowMarshal **quiso**. Los
otros salen de mirar el repositorio, porque **Git es la autoridad sobre lo que
existe de verdad**.

`workspace list` muestra ambas columnas, `Recorded` y `Git`, y esa es la gracia:

```text
 Workspace     Kind         Assignment     Agent   Recorded   Git     HEAD
 ─────────────────────────────────────────────────────────────────────────
 WS-J5P4V136   ASSIGNMENT   ASG-YTR4M669   fake    READY      DIRTY   1682f222
```

---

## 4. Ramas

```text
flowmarshal/<task-id>/<workspace-id>
flowmarshal/<task-id>/integration
```

Por ejemplo:

```text
flowmarshal/fm-20260806-kh2pe2h2/ws-j5p4v136
```

El nombre se deriva **solo de identificadores**. El título de la tarea nunca
entra: puede llevar espacios, acentos o el nombre de un cliente, y nada de eso
pertenece a un ref compartido.

El prefijo `flowmarshal/` responde "¿esta rama es nuestra?" sin consultar nada,
que es lo que permite negarse a borrar cualquier rama ajena.

Se valida con `git check-ref-format --branch` —Git tiene la última palabra— más
una política local más estricta: longitud, nombres de dispositivo reservados de
Windows (`con`, `nul`, `com1`…) y sufijos `.lock`.

---

## 5. Rutas

```text
%LOCALAPPDATA%\FlowMarshal\w\<repo-fingerprint>\<task-short>\<workspace-short>
```

```text
C:\Users\<usuario>\AppData\Local\FlowMarshal\w\9c1c7b431fc2\20260806-kh2pe2h2\j5p4v136
```

Corto a propósito. Windows limita la mayoría de rutas a 260 caracteres y los
archivos del proyecto se anidan por debajo, así que cada carácter aquí es uno
menos disponible para `node_modules` o para un paquete Java profundo. De ahí `w`
en lugar de `worktrees`, y de ahí que los prefijos constantes `FM-` y `WS-` se
recorten.

El **fingerprint** son 12 caracteres de SHA-256 sobre la ruta canónica del
repositorio, plegada a minúsculas porque en Windows `C:\Repos\app` y
`c:\repos\app` son el mismo sitio. Se usa un hash para que el nombre no herede la
longitud de la ruta ni la exponga.

Configurable:

```yaml
workspace:
  root: null                    # null usa <storage.root>\w
  path_warning_threshold: 200   # margen de 60 caracteres bajo MAX_PATH
```

Antes de crear nada se comprueba la longitud prevista. **No se presupone que
`LongPathsEnabled` esté activo.**

---

## 6. El commit base

Un worktree parte del `base_commit` que la tarea registró al crearse, **no de
donde apunte la rama base ahora**.

```text
lunes    task create        base_commit = abc123
martes   main avanza        main → def456
jueves   workspace prepare  el worktree parte de abc123
```

La rama base es información descriptiva; el commit base es el origen
reproducible. Si ese commit ya no existe —tras un reset o un force-push— la
preparación se niega con un mensaje explícito en vez de ramificar desde otro
sitio en silencio.

---

## 7. El relevo reutiliza el workspace

```text
ASG-A (RUNNING)  ──┐
                   │  checkpoint desde el worktree
                   │  HANDOFF_COMPLETED
                   ▼
ASG-A → HANDED_OFF     ASG-B → READY
                   └──── mismo WS-1, misma rama, mismos cambios sin confirmar
```

**No se crea rama nueva. No se crea worktree nuevo.** La asignación entrante
hereda todo lo que había dentro, que es justamente el contexto que un relevo
debe transferir.

El agente destino puede ser el mismo (reinicio por límite de cuota). Lo
obligatorio es que la asignación sea nueva.

---

## 8. Workspace de integración

```powershell
flowmarshal workspace prepare-integration <task>
```

Crea una rama `flowmarshal/<task>/integration` y su worktree desde el mismo
commit base. **No fusiona nada**: solo prepara el sitio donde la fase 7 combinará
las ramas de los agentes. Como máximo uno activo por tarea.

---

## 9. Retirada

```powershell
flowmarshal workspace remove <task> --workspace <ws> [--force] [--delete-branch] [--reason "..."]
```

| Situación | Por defecto |
| --- | --- |
| Cambios sin confirmar | Se rechaza; `--force` acepta la pérdida |
| Rama | Se conserva; `--delete-branch` la borra si es seguro |
| Historial y checkpoints | Se conservan **siempre** |

`--force` y `--delete-branch` son opciones separadas porque son decisiones
distintas. Detalle de las garantías en
[`worktree-safety.md`](worktree-safety.md).

---

## 10. Reconciliación

```powershell
flowmarshal workspace reconcile <task> --check    # informa; sale 1 si hay divergencia
flowmarshal workspace reconcile <task> --repair   # aplica solo lo no destructivo
```

Compara las tres fuentes y detecta:

| Divergencia | ¿`--repair` puede? |
| --- | --- |
| `STALE_METADATA` | Sí: reescribe la copia desde el log |
| `MISSING_WORKTREE` | Sí: lo marca `MISSING`, sin borrar nada |
| `PRUNABLE_WORKTREE` | Sí: poda metadatos de un directorio que ya no existe |
| `ORPHANED_WORKTREE` | No |
| `PATH_MISMATCH` | No |
| `BRANCH_MISMATCH` | No |
| `DIRECTORY_NOT_A_WORKTREE` | No |

`--repair` **no puede** borrar directorios desconocidos, eliminar ramas,
descartar cambios ni elegir entre dos workspaces ambiguos. Eso necesita una
persona, y el informe lo dice.

Solo se consideran huérfanos los worktrees **bajo la raíz administrada**: uno que
el usuario creó en otro sitio no es asunto de FlowMarshal.

---

## 11. Persistencia

```text
%LOCALAPPDATA%\FlowMarshal\
├── tasks\<task-id>\
│   ├── task.yaml
│   ├── state.yaml
│   ├── events.jsonl
│   ├── checkpoints\
│   ├── plans\<plan-id>\          (fase 4)
│   └── workspaces\<workspace-id>.yaml
└── w\<repo-fingerprint>\<task-short>\<workspace-short>\
```

`workspaces/<id>.yaml` es **auxiliar**: existe para poder leer qué es un
workspace sin replicar un log, y para que la reconciliación tenga una tercera
opinión. El event log sigue siendo canónico para la intención y Git para la
existencia.

---

## 12. Lo que la fase 3 no hace

- No ejecuta `claude`, `codex`, `agent` ni `agy`. Solo el agente `fake`.
- No fusiona ramas ni resuelve conflictos: el workspace de integración se
  prepara vacío.
- No arranca automáticamente el destino de un relevo.
- No hay seguridad entre procesos: dos FlowMarshal a la vez sobre la misma tarea
  pueden pisarse ([ADR-0006](adr/0006-event-log-and-state-projection.md)).
- No reasigna un worktree movido a mano con `git worktree move`: lo detecta y
  pide intervención.
