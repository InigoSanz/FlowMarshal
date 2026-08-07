# ADR-0010 — Las revisiones de un plan son inmutables y verificables

- **Estado**: aceptada
- **Fecha**: 2026-08-07
- **Fase**: 4

## Contexto

Un plan reparte una tarea entre varios agentes. Se genera, se lee, se discute,
se corrige y en algún momento se **aprueba**: ese momento convierte un documento
en trabajo real, con ramas, worktrees y procesos detrás.

Entre "se genera" y "se aprueba" hay tiempo. Y en ese tiempo el plan cambia:
el usuario edita el YAML, pide otra propuesta al planificador, ajusta el reparto
de rutas. Si el fichero del plan se sobrescribe en cada cambio, aprobar deja de
ser una afirmación comprobable:

- Nadie puede decir *qué* se aprobó, solo *que* se aprobó.
- Un cambio hecho entre la revisión y la aprobación no deja rastro.
- El log de eventos apunta a un fichero cuyo contenido ya no es el mismo.

Es exactamente el problema que [ADR-0006](0006-event-log-and-state-projection.md)
resuelve para el estado: el log es la verdad, y la verdad no se sobrescribe.

## Decisiones

### 1. Una revisión se escribe una vez y no se toca nunca más

```text
<task>/plans/PLAN-XXXXXXXX/
  plan.yaml                 resumen legible, sí se regenera
  revisions/0001.yaml       inmutable
  revisions/0001.context.yaml
  revisions/0002.yaml       inmutable
  revisions/0002.context.yaml
```

`FileSystemPlanRepository.write_revision` **se niega** a sobrescribir un
artefacto existente. Editar un plan no modifica una revisión: crea la siguiente.

### 2. El digest es SHA-256 de los bytes exactos del fichero

No del modelo, no de una representación interna: de lo que hay en disco. Así
cualquiera puede comprobarlo sin FlowMarshal:

```powershell
Get-FileHash .\revisions\0002.yaml -Algorithm SHA256
```

El YAML se escribe en forma canónica (`sort_keys=True`, un único estilo de
volcado), de modo que dos ejecuciones que produzcan el mismo plan producen los
mismos bytes y, por tanto, el mismo digest. El orden de los campos no puede
cambiar un digest, y un diff entre dos revisiones solo muestra lo que de verdad
cambió.

El digest lleva prefijo `sha256:` para que nunca se confunda con un hexadecimal
suelto en una traza.

### 3. Se lee verificando

`read_revision(..., expected_digest=...)` compara antes de devolver nada. Un
artefacto editado a mano después de haberse registrado **no se muestra como si
fuera el plan**: se informa con `PlanDigestMismatchError`, y ni `plan show` ni
`plan approve` continúan.

### 4. El artefacto se escribe antes que el evento, y se compensa si falla

El evento referencia el digest, así que el fichero tiene que existir primero. Si
el `append` al log falla después, la revisión recién escrita **se borra**:

```text
write_revision  →  events.append  →  (falla)  →  discard_revision
```

Solo se borra el fichero que esa operación acaba de crear. Las revisiones
anteriores son inmutables y ningún rollback las toca.

Si el borrado también falla, se lanza `PlanCompensationError` diciendo las dos
cosas que salieron mal y qué fichero quedó huérfano. Callarse el segundo fallo
dejaría un artefacto que parece real y no lo es.

### 5. Los campos generados nunca vienen del fichero

`plan_id`, `revision`, `created_at` y `digest` se aceptan en un `PlanDocument`
—para que la salida de `plan show` se pueda editar y volver a importar— y se
**descartan**: FlowMarshal los asigna siempre. Confiar en un `plan_id` escrito en
un fichero permitiría que una importación sobrescribiera la historia de otro
plan.

## Alternativas consideradas

**Un solo `plan.yaml` mutable con el histórico dentro** — Un fichero que crece y
se reescribe entero en cada cambio. Descartada: reescribirlo invalida el digest
de todo lo anterior, que es justo lo que había que conservar.

**Guardar el plan dentro del evento** — Evitaría el problema de dos fuentes.
Descartada: un plan con veinte asignaciones y sus rutas no cabe en un evento
razonable, y el log dejaría de poder leerse línea a línea.

**Digest del modelo en memoria** — Más fácil de calcular y estable ante cambios
de formato. Descartada: dejaría de ser comprobable desde fuera, que es la mitad
del valor.

## Consecuencias

**Positivas**

- Una aprobación nombra algo concreto y comprobable.
- El historial de un plan se lee como una secuencia de decisiones.
- Editar un artefacto a mano se detecta, no se ignora.
- Los digests son verificables con cualquier herramienta SHA-256.

**Negativas**

- Más ficheros en disco: una revisión descartada sigue ocupando sitio.
- La forma canónica no es la más bonita de leer: los campos van alfabéticos.
- El orden "artefacto antes que evento" obliga a compensar, y compensar es
  código que casi nunca se ejecuta y aun así hay que probar.

**Neutras**

- `plan.yaml` sigue siendo un resumen regenerable; no contiene nada que el log
  no tenga ya.
