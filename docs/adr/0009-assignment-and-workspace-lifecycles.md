# ADR-0009 — Asignación y workspace son ciclos de vida distintos

- **Estado**: aceptada
- **Fecha**: 2026-08-06
- **Fase**: 3

## Contexto

La fase 2 creaba una asignación con un solo evento, `ASSIGNMENT_STARTED`: la
asignación nacía ya en marcha. Bastaba mientras solo hubiera un agente falso y
ningún espacio de trabajo.

Deja de bastar en cuanto aparecen dos cosas:

- **Preparación previa.** Un plan (fase 4) reparte una tarea entre varios
  agentes y necesita declarar las asignaciones y montar sus worktrees *antes* de
  que nadie arranque. Con un único evento, declarar equivale a ejecutar.
- **Worktrees.** Crear un worktree es una operación con partes móviles que puede
  fallar. Si no hay un estado intermedio, un fallo al preparar obliga a elegir
  entre inventar una asignación que no existe o perder la intención de crearla.

Y una pregunta que la fase 2 dejó abierta: cuando `A` releva a `B`, ¿`B` recibe
un espacio de trabajo nuevo?

## Decisiones

### 1. Tres eventos, tres estados

```text
ASSIGNMENT_CREATED   → PENDING    declarada, sin worktree, sin agente
WORKSPACE_PREPARED   → READY      tiene rama y worktree; puede arrancar
ASSIGNMENT_STARTED   → RUNNING    el agente está trabajando dentro
```

El proyector **rechaza** un `ASSIGNMENT_STARTED` sobre una asignación que no esté
`PENDING` o `READY`, igual que rechaza uno sobre una tarea que no esté `ACTIVE`.
Los estados no son etiquetas decorativas: son lo que hace imposible una historia
incoherente.

Si la preparación del worktree falla, la asignación **se queda en `PENDING`**. Es
una declaración real de intención y descartarla perdería información; el mensaje
de error dice exactamente cómo reintentar:

```text
Assignment ASG-YTR4M669 was created and is still PENDING.
Retry with 'flowmarshal workspace prepare <task> --assignment ASG-YTR4M669'
once the problem is resolved.
```

### 2. El workspace es una entidad aparte, y sobrevive a la asignación

Una asignación es *un agente haciendo un turno*. Un workspace es *una línea de
trabajo*: una rama, un worktree, un conjunto de cambios sin confirmar.

Varias asignaciones consecutivas comparten uno. Por eso `Workspace` guarda
`assignment_ids` (todas las que lo han usado) y `active_assignment_id` (la que
responde ahora), y no al revés.

### 3. Un relevo reutiliza el workspace

**No crea rama nueva. No crea worktree nuevo.**

Un relevo significa que otra sesión continúa el mismo trabajo, no que empiece
otro. La asignación entrante hereda el worktree, la rama y **todos los cambios
sin confirmar que ya había dentro**. Es exactamente lo que necesita: continuar
donde el anterior lo dejó.

La asignación destino guarda `predecessor_assignment_id`,
`predecessor_agent_id`, `source_checkpoint_id` y `workspace_id`, y el workspace
cambia su `active_assignment_id`. Todo en un único evento
`HANDOFF_COMPLETED`, para que la proyección no pueda observar un estado a
medias ([ADR-0006](0006-event-log-and-state-projection.md)).

El agente destino **puede ser el mismo** (`fake → fake`, `claude → claude`): es
el caso de reinicio por límite de cuota. Lo obligatorio es que la asignación sea
nueva, no que el agente lo sea.

### 4. Las asignaciones paralelas sí tienen workspaces distintos

Dos líneas de trabajo independientes nunca comparten un worktree modificable.
Backend y frontend obtienen ramas distintas, rutas distintas e identificadores
de workspace distintos. Es la regla que hace posible ejecutar agentes en
paralelo en la fase 5.

### 5. `task start --agent` sigue funcionando

El comando de la fase 2 se conserva como **atajo** sobre los tres pasos:

```text
flowmarshal task start <task> --agent fake
  = task assign  +  workspace prepare  +  task start --assignment
```

`--agent` y `--assignment` no se pueden combinar: son dos formas distintas de
pedir lo mismo y aceptar ambas obligaría a inventar una precedencia.

### 6. Los logs de la fase 2 se siguen leyendo

Aquellos registros no tienen `ASSIGNMENT_CREATED`: en su día, arrancar era lo que
traía una asignación a la existencia. El proyector trata un `ASSIGNMENT_STARTED`
sobre una asignación inexistente como "crear y arrancar", que es lo que
significaba entonces.

Es una regla de compatibilidad explícita y con test propio, no una permisividad
accidental. Esas asignaciones no tienen workspace y siguen operando sobre el
checkout principal; cualquiera creada desde la fase 3 está aislada.

## Alternativas consideradas

**Un solo evento con un campo de estado** — `ASSIGNMENT_CHANGED` con el estado
dentro. Descartada: el payload tendría que ser opcional en casi todos sus campos
y el proyector volvería a mirar dentro para decidir qué hacer, que es justo lo
que la unión discriminada evita.

**Que el workspace sea un campo de la asignación** — Más simple hasta el primer
relevo. Entonces habría que copiar la rama y la ruta a la nueva asignación y
mantener las dos copias sincronizadas, o inventar un "workspace heredado" que ya
es una entidad aparte con otro nombre.

**Crear un worktree nuevo en cada relevo** — Descartada de plano: perdería los
cambios sin confirmar del agente anterior, que es precisamente el contexto que
un relevo debe transferir.

## Consecuencias

**Positivas**

- La fase 4 puede planificar sin ejecutar.
- Un fallo al preparar deja un estado claro y reintentable.
- Un relevo conserva el trabajo en curso sin copiar nada.
- Un workspace tiene una historia legible: qué asignaciones lo han usado.

**Negativas**

- Tres eventos donde antes había uno: el log de una tarea es más largo.
- Más estados que explicar en la documentación y comprobar en el proyector.
- La regla de compatibilidad con la fase 2 es deuda: desaparecerá cuando ya no
  queden logs de aquella época.

**Neutras**

- `task start --agent` sigue siendo el camino corto para el caso de un solo
  agente, que es el habitual mientras no exista planificación.
