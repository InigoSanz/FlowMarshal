# ADR-0014 — Una asignación es el trabajo; una ejecución es un proceso

- **Estado**: aceptada
- **Fecha**: 2026-08-07
- **Fase**: 5

## Contexto

Hasta la fase 4 una asignación tenía un `execution_id` y se acabó: el agente
falso arrancaba una vez, en proceso, y terminaba. La distinción entre "el
trabajo asignado" y "el proceso que lo hace" no costaba nada porque solo había
uno de cada.

Con CLIs reales deja de ser cierto. Una misma asignación puede necesitar:

- varios turnos del mismo agente, porque preguntó algo;
- un reintento tras un límite de cuota;
- una continuación con la sesión nativa reanudada;
- y, tras un relevo, seguir viva en otra asignación.

Cada uno de esos es un proceso distinto, con su PID, su código de salida, su
sesión, sus logs y su clasificación. Meterlos todos en un campo de la asignación
significaba perder todos menos el último.

## Decisiones

### 1. `AgentExecution` es una entidad, con identidad propia

```text
EXEC-XXXXXXXX
```

Prefijo nuevo: las fases 2 a 4 usaban `EXE-`, que se sigue **leyendo** para no
romper historiales antiguos, pero nada nuevo lo genera. Cada ejecución tiene su
directorio:

```text
tasks/<task-id>/runs/EXEC-XXXXXXXX/
├── execution.yaml    qué se lanzó y cómo acabó (escritura atómica)
├── result.yaml       lo que concluyó FlowMarshal + lo que dijo el agente
├── stdout.log        crudo, redactado y acotado
├── stderr.log
└── events.jsonl      el stream del proveedor, normalizado
```

### 2. Dos vocabularios de estado, deliberadamente distintos

`ExecutionStatus` describe el proceso (`RUNNING`, `SUCCEEDED`, `NEEDS_INPUT`,
`BLOCKED_QUOTA`, `TIMED_OUT`, `INTERRUPTED`, `FAILED`). `AssignmentStatus` sigue
describiendo el trabajo. El puente es una función pura,
`assignment_status_for()`, y su primera línea es la regla que sostiene la fase:

```text
execution SUCCEEDED → assignment WAITING_FOR_USER
```

**Un proceso que sale con 0 no es una asignación terminada.** Salió bien; qué
significa eso lo decide una persona (fase 5) y lo decidirá la verificación
(fase 7). `COMPLETED` no lo pone nunca una ejecución.

### 3. El supervisor es el único que convierte una asignación en un proceso

`AgentExecutionSupervisor` construye la invocación a través del adaptador, la
lanza a través de `ProcessRunner`, transmite la salida a los logs de esa
ejecución, la clasifica, comprueba el alcance y lo registra todo. No hay ninguna
otra ruta a un `create_subprocess_exec`.

### 4. El evento de inicio se escribe antes de lanzar, y el de fin siempre

Una ejecución que el log abre y nunca cierra es indistinguible de una que murió
con la máquina. Por eso toda la región posterior al evento de inicio está
protegida: un Ctrl+C que llega **antes** de que el proceso arranque también
registra el cierre.

El orden inverso —lanzar y luego registrar— dejaría un agente escribiendo en el
worktree del que nadie tiene noticia.

### 5. El log de la tarea guarda ciclo de vida; los detalles van aparte

`AGENT_EXECUTION_STARTED`, `AGENT_EXECUTION_FINISHED` y
`AGENT_EXECUTION_BLOCKED` en `events.jsonl` de la tarea. El stream del proveedor,
en `runs/<id>/events.jsonl`. Un historial de tarea con una línea por token sería
ilegible, y dejaría de servir para lo que existe.

Solo `AGENT_EXECUTION_FINISHED` cambia el estado de una asignación: hay
exactamente un sitio donde eso puede pasar.

### 6. Las sesiones se recogen, no se buscan

Cuando un CLI imprime un identificador de sesión, se normaliza a
`AgentSessionReference` y se guarda. FlowMarshal **no** lee `~/.claude`,
`~/.codex` ni ninguna base de datos privada del proveedor: una sesión que el CLI
no ofreció es una sesión que FlowMarshal no tiene.

Una continuación sin sesión reanudable no falla: empieza una nueva con la tarea,
el estado de Git, el último checkpoint y el mensaje del usuario. Peor, pero
honesto.

## Alternativas consideradas

**Un campo `executions: list[...]` dentro de la asignación** — Más simple de
proyectar. Descartada: la asignación es un modelo del *trabajo*, y meterle
dentro los PIDs y códigos de salida de cuatro procesos la convierte en un log.

**Reutilizar `ExecutableAgentAdapter`** (la interfaz del agente falso) para las
CLIs reales. Descartada: sus métodos significan otra cosa (`start()` devuelve una
ejecución en proceso). Un cuarto contrato, `ManagedAgentAdapter`, dice lo que
realmente hacen los adaptadores reales: describir su invocación, leer su salida
y declarar cómo son sus fallos.

**Marcar `COMPLETED` con exit code 0** — Lo que casi todo el mundo espera.
Descartada por la razón por la que existe el producto: terminar se demuestra.

## Consecuencias

**Positivas**

- Un turno fallido no borra el anterior: la historia de una asignación se lee.
- `execution list/show` da lo que hace falta para diagnosticar sin abrir YAML.
- Reanudar una sesión nativa es posible sin tocar datos privados.
- El cierre garantizado hace que `execution reconcile` sea para crashes reales,
  no para descuidos de FlowMarshal.

**Negativas**

- Más directorios en disco y un modelo más que mantener.
- Dos vocabularios de estado que hay que explicar y no confundir.
- El paso humano de `accept-assignment` es fricción real; es deliberada, y
  desaparece cuando la fase 7 la sustituya por verificación.

**Neutras**

- `task complete-assignment` sigue siendo la utilidad del agente falso de la
  fase 4, sin reutilizarse para agentes reales.
