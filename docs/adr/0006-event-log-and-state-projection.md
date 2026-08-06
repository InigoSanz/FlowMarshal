# ADR-0006 — `events.jsonl` como historial canónico y `state.yaml` como proyección

- **Estado**: aceptada
- **Fecha**: 2026-08-06
- **Fase**: 2

## Contexto

Una tarea de FlowMarshal vive entre invocaciones: se crea hoy, se arranca una
asignación mañana, se releva a otro agente la semana siguiente. Cada comando es
un proceso corto y separado, así que el estado tiene que estar en disco.

Requisitos:

- reconstruir qué pasó y en qué orden;
- detectar cuándo el estado guardado ya no se corresponde con la realidad;
- que un fallo a mitad de escritura no destruya información;
- soportar escrituras concurrentes desde varias corrutinas;
- ser legible a mano cuando algo va mal.

## Alternativas consideradas

**Solo `state.yaml` mutable** — Un único archivo que se lee, se modifica y se
reescribe. Descartada: no hay historial, así que no se puede responder "¿cuándo
pasó esto y por qué?", que es justo lo que un relevo necesita. Además cualquier
error de escritura pierde información de forma irrecuperable.

**SQLite desde el principio** — Transaccional, con bloqueo entre procesos
resuelto. Descartada *por ahora*: excluida explícitamente del alcance de la fase
2, y un archivo binario no se inspecciona con un editor cuando el sistema está
en un estado raro. Volverá cuando haga falta consultar, medir o comparar muchas
ejecuciones.

**Un archivo por evento** — Fácil de escribir atómicamente. Descartada: miles de
archivos diminutos, ordenación dependiente del nombre y un `dir` inutilizable.

## Decisión

**`events.jsonl` es el historial canónico. `state.yaml` es una proyección
derivada y desechable.**

Nada imprescindible vive solo en la proyección. Si `state.yaml` desaparece se
regenera; si discrepa del log, gana el log.

### Formato del log

- Una línea UTF-8 por evento, JSON compacto, salto de línea final.
- `sequence` monotónica por tarea, empezando en 1, sin huecos ni duplicados.
- `schema_version` en cada línea; un valor desconocido se rechaza, no se adivina.
- Los eventos son una unión discriminada de Pydantic sobre `event_type`, así que
  cada tipo lleva exactamente su payload y un payload mal formado falla en la
  frontera, no como un `KeyError` dentro del proyector.
- Límite de 64 KiB por evento. Los blobs grandes van a archivos de checkpoint:
  una línea gigante hace lento leer todo el historial y fácil truncarlo.

### Durabilidad

Cada append abre en modo `ab`, escribe, hace `flush` y `os.fsync` **antes** de
devolver éxito. La operación se ejecuta fuera del bucle de eventos con
`asyncio.to_thread`, porque `fsync` bloquea.

`state.yaml` y los manifiestos de checkpoint se reemplazan atómicamente:
temporal en el mismo directorio → `flush` → `fsync` → `os.replace`. Un lector ve
la versión anterior o la nueva, nunca media.

### Concurrencia: un lock por tarea

Las escrituras se serializan con un `asyncio.Lock` **por tarea**, no uno global.
El número de secuencia se elige dentro de ese lock, que es exactamente lo que
garantiza que sea único y contiguo.

Un lock global habría sido más simple y estaría mal: en la fase 5 varios agentes
trabajarán sobre tareas distintas y no deben esperarse entre sí.

> **Garantía exacta: un único proceso.**
>
> Esto protege corrutinas concurrentes **dentro de un proceso FlowMarshal**. No
> hay ninguna protección entre procesos: dos FlowMarshal escribiendo a la vez en
> la misma tarea pueden intercalar líneas y corromper el log.
>
> La fase 2 no lo necesita —cada comando es una invocación corta— y no se
> afirma una garantía que no existe. Lo que sí existe es **detección**: la
> lectura valida cada línea y rechaza duplicados, huecos, desorden, tareas
> mezcladas y esquemas desconocidos.

Estrategia futura, cuando la fase 5 ejecute agentes en paralelo de verdad:

1. un lock de archivo del sistema operativo sobre `events.jsonl` (`msvcrt.locking`
   en Windows), suficiente si los escritores siguen siendo procesos FlowMarshal;
2. SQLite con WAL, si además hace falta consultar el historial;
3. un único proceso supervisor propietario de la escritura, si el modelo de
   ejecución acaba justificándolo.

### Corrupción: detectar, nunca reparar

Al leer se valida cada línea y se informa del **número de línea exacto**:

| Problema | Excepción |
| --- | --- |
| JSON inválido, payload inválido, línea en blanco, no-UTF-8 | `CorruptEventLogError` |
| Archivo sin salto de línea final (último evento truncado) | `CorruptEventLogError` |
| Secuencia duplicada, hueco o desorden | `EventSequenceError` |
| Evento de otra tarea | `EventTaskMismatchError` |
| `schema_version` desconocida | `UnsupportedEventSchemaError` |

Nada se salta en silencio. Un evento que no se entiende es un agujero en el
historial canónico, y una proyección que discrepa calladamente de la realidad es
peor que un error.

### El proyector

`TaskProjector` es puro: sin E/S, sin Git, sin Typer, sin reloj. La misma
secuencia produce siempre el mismo estado, que es lo que hace `state.yaml`
desechable y `task rebuild-state --check` significativo.

También rechaza historiales imposibles en lugar de inventar un estado plausible:
un `ASSIGNMENT_STARTED` sobre una tarea que no está `ACTIVE`, un checkpoint de
una asignación inexistente, un relevo cuyo origen ya fue relevado.

### El relevo, un solo evento

`HANDOFF_COMPLETED` lleva las dos partes: asignación origen, su estado final,
asignación destino, agente destino, checkpoint y motivo. Un solo evento mueve
ambos lados, así que la proyección **nunca** puede observar un origen relevado
hacia un destino que todavía no existe.

## Consecuencias

**Positivas**

- El historial completo es auditable y legible con cualquier editor.
- `state.yaml` se puede borrar sin perder nada.
- `task rebuild-state --check` sale con código distinto de cero si la caché ha
  derivado, lo que lo hace usable desde un script.
- La corrupción se localiza en una línea concreta.
- Las tareas no se bloquean entre sí.

**Negativas**

- Proyectar cuesta leer todo el log. Irrelevante con cientos de eventos; si
  llegan a ser cientos de miles, hará falta un snapshot con sequence de corte.
- Sin seguridad multiproceso. Documentado arriba, y detectable.
- Dos representaciones del mismo estado que pueden divergir. Mitigado: la
  proyección se reescribe tras cada append y `--check` compara ambas.

**Neutras**

- El directorio de una tarea contiene JSONL, YAML y parches. Cada formato para
  lo que sirve: JSONL para añadir, YAML para leer, parches para `git apply`.
