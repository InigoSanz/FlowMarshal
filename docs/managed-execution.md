# Ejecución gestionada

Cómo FlowMarshal lanza un CLI real, lo vigila y registra lo que pasó. Refleja lo
implementado en la **fase 5**, en modo headless: la sesión interactiva es la
fase 6.

Decisiones de fondo:
[ADR-0013](adr/0013-runtime-agent-capability-probing.md),
[ADR-0014](adr/0014-managed-agent-execution.md),
[ADR-0015](adr/0015-single-writer-task-lease.md) y
[ADR-0016](adr/0016-safe-headless-provider-policy.md).

---

## 1. El flujo

```text
asignación READY o PENDING
        │
        │  probe: ¿este CLI tiene un modo de escritura acotado?
        ▼
   invocación construida        argv exacto, prompt por stdin
        │  AGENT_EXECUTION_STARTED
        ▼
   proceso en marcha            stdout/stderr transmitidos a runs/<EXEC-…>/
        │
        │  parser del proveedor → eventos neutrales
        ▼
   clasificación                SUCCESS · NEEDS_INPUT · QUOTA · AUTH · …
        │  comprobación de alcance contra los path claims
        │  AGENT_EXECUTION_FINISHED  (+ AGENT_EXECUTION_BLOCKED si procede)
        ▼
   asignación WAITING_FOR_USER  ← un exit 0 NO es una asignación terminada
        │
flowmarshal task accept-assignment
        │  ASSIGNMENT_COMPLETED
        ▼
   asignación COMPLETED         y sus dependientes se desbloquean
```

---

## 2. Construcción de la invocación

Separada en cuatro pasos, cada uno en su sitio:

| Paso | Quién | Dónde |
| --- | --- | --- |
| Detectar capacidades | el adaptador | `agents/<proveedor>.py` |
| Construir el argv | el adaptador | `build_execution` / `build_planning` |
| Lanzar el proceso | `ProcessRunner` | `processes/asyncio_runner.py` |
| Parsear la salida | el parser del proveedor | `agents/parsers/` |
| Clasificar el final | función pura | `domain/managed.py` |

Un `AgentInvocation` es inmutable e inspeccionable: `flowmarshal run --dry-run`
imprime exactamente eso. Si FlowMarshal no puede enseñarte lo que va a ejecutar,
no debería ejecutarlo.

```text
would run     claude --print --permission-mode acceptEdits
              --output-format stream-json --verbose
```

Nunca hay `shell=True`, ni concatenación de cadenas, ni `cmd.exe /c` envolviendo
nada: los argumentos son una lista desde que se crean hasta que llegan al SO.

---

## 3. El prompt

Se entrega **por stdin** siempre que el CLI lo admita, que es el caso de los dos
proveedores ejecutables hoy. Ventajas concretas: no hay límite de longitud del
que preocuparse, no aparece en un listado de procesos, y no puede ser mutilado
por comillas.

Cuando un proveedor solo acepta el prompt como argumento, hay un límite duro de
8 000 caracteres y un error accionable **antes** de la llamada:

```text
Error: The prompt for agent 'x' is 9123 characters, over the 8000 character
limit for command-line delivery.
```

Windows corta una línea de comandos a ~32 767 caracteres sin avisar, y un agente
que recibió medio briefing es peor que un agente que no arrancó.

El contenido del prompt lo construye `ExecutionPromptBuilder`, que es
**neutral**: el mismo texto va a todos los proveedores. Lo que cambia entre CLIs
es la invocación, no lo que se les pide. Ver
[`execution-lifecycle.md`](execution-lifecycle.md).

---

## 4. Concurrencia

```powershell
flowmarshal run <task-id> --max-parallel 2
```

El planificador mira el estado de la tarea, elige lo que puede arrancar, arranca
hasta `max_parallel`, y vuelve a mirar en cuanto uno termina. No hay un plan de
ejecución almacenado: **el estado de la tarea es el plan**, que es lo que hace
que volver a ejecutar `run` continúe en vez de empezar de cero.

Solo se arrancan asignaciones `PENDING` o `READY`. Una que ya tuvo su turno
—terminada a la espera de aceptación, sin cuota, interrumpida— **no se reintenta
sola**: qué pasa después es una decisión, y reintentar en bucle gastaría cuota o
pisaría trabajo pendiente de revisar.

Opciones:

```powershell
flowmarshal run <task> --max-parallel 3
flowmarshal run <task> --assignment ASG-XXXXXXXX
flowmarshal run <task> --dry-run
flowmarshal run <task> --model claude=<modelo> --model codex=<modelo>
```

`--model` solo se aplica si la sonda encontró un flag de modelo en ese CLI; si
no, se ignora con un aviso en el log. FlowMarshal **no valida nombres de modelo**
contra ninguna lista: la última palabra la tiene el proveedor.

`--max-parallel` acepta de 1 a 8. Ni cero ni un número absurdo: cada agente tiene
su worktree y su sesión, y una máquina con dieciséis agentes a la vez ha dejado
de ser supervisable por la persona que está delante.

---

## 5. El lease de escritura

Mientras `run` trabaja, mantiene un *lease* sobre la tarea. Otro terminal puede
leer sin problemas; otro comando que **escriba** se rechaza:

```text
Error: Task FM-20260807-A1B2C3D4 is currently controlled by FlowMarshal
process 12345 (flowmarshal run FM-…, started 2026-08-07T09:14:03Z).
Read-only commands ('status', 'logs', 'task show', 'execution list') are still
available.
```

La autoridad es el bloqueo del sistema operativo, no el fichero: si el proceso
muere, el núcleo lo libera y el siguiente escritor entra sin limpiar nada
([ADR-0015](adr/0015-single-writer-task-lease.md)). `run --dry-run` no lo toma,
porque no muta nada.

---

## 6. Ctrl+C

```text
capturar la interrupción
cancelar todos los procesos activos
terminar sus árboles de procesos
registrar cada ejecución como INTERRUPTED
dejar los worktrees exactamente como están
liberar el lease
```

**No se revierte nada.** Lo que los agentes escribieron sigue ahí, sin confirmar,
en sus worktrees. Las asignaciones quedan en `BLOCKED`, que es recuperable: se
continúan con `task continue-assignment` o se relevan con `handoff`. No se marcan
`CANCELLED`, porque `CANCELLED` es terminal y el trabajo no lo está.

---

## 7. Logs y redacción

```text
tasks/<task-id>/runs/EXEC-XXXXXXXX/
├── execution.yaml    escritura atómica
├── result.yaml       escritura atómica
├── stdout.log        incremental
├── stderr.log        incremental
└── events.jsonl      incremental
```

Son locales, están fuera de Git y tienen un tope configurable
(`execution.log_max_bytes`, 10 MiB por defecto). Al alcanzarlo se corta con un
marcador explícito:

```text
... [FlowMarshal truncated this stream at 10485760 bytes]
```

La **redacción es de esfuerzo razonable, y se dice**: reemplaza formas conocidas
—prefijos de clave (`sk-`, `ghp_`, `xox…`), cabeceras `Bearer`, asignaciones a
nombres tipo `api_key`— y el valor de flags como `--token`. Se puede ampliar:

```yaml
execution:
  redaction_patterns: ["INTERNAL-[0-9]+"]
  secret_flags: ["--house-key"]
```

**No puede detectar un secreto arbitrario.** Una cadena aleatoria de 40
caracteres es indistinguible de un hash de commit, y una contraseña que parece
prosa parece prosa. Un patrón que atrapase todo eso llenaría los logs de
`[REDACTED]` y nadie volvería a leerlos.

---

## 8. Configuración

```yaml
execution:
  max_parallel: 2
  default_timeout_seconds: 3600
  log_max_bytes: 10485760
  redaction_patterns: []
  secret_flags: []

agents:
  claude:
    executable: claude
    enabled: true
    model: null
    planning_timeout_seconds: 600
    planning_retry_attempts: 1
```

FlowMarshal **no escribe** en `~/.claude`, `~/.codex`, `~/.cursor` ni
equivalentes, y no copia su configuración. Los procesos heredan el entorno normal
del usuario para que encuentren su autenticación; ese entorno no se serializa, no
se registra y no se muestra.
