# ADR-0011 — La aprobación de un plan es un único evento agregado

- **Estado**: aceptada
- **Fecha**: 2026-08-07
- **Fase**: 4

## Contexto

Aprobar un plan materializa todas sus asignaciones. Un plan con tres
asignaciones se convierte en tres `ASG-XXXXXXXX` reales, con sus dependencias
traducidas a identificadores reales, sus rutas reclamadas y sus criterios de
aceptación repartidos.

La forma obvia sería emitir un `ASSIGNMENT_CREATED` por cada una. Pero el log es
la verdad ([ADR-0006](0006-event-log-and-state-projection.md)), y esa forma
admite un estado que no debería existir: **medio plan aprobado**.

```text
PLAN_APPROVED
ASSIGNMENT_CREATED  api
ASSIGNMENT_CREATED  web
← el proceso muere aquí
(falta docs, que dependía de las dos anteriores)
```

Al releer ese log, la tarea tiene un plan aprobado y dos de las tres
asignaciones que prometía. No hay forma de distinguirlo de un plan que
legítimamente tenía dos. Y `docs`, que era quien iba a integrar, no existe.

## Decisiones

### 1. Un evento, todas las asignaciones

`PLAN_APPROVED` lleva dentro la lista completa de `ApprovedAssignmentMapping`:

```yaml
event_type: PLAN_APPROVED
payload:
  plan_id: PLAN-7QK3M2XA
  revision: 2
  digest: "sha256:1f0c…"
  assignments:
    - key: api
      assignment_id: ASG-4T7BQ1ZC
      agent_id: fake
      depends_on: []
      path_claims: [{pattern: "src/api/**", mode: OWNER}]
      acceptance_criteria: [AC-001]
      verification_checks: [tests]
    - key: web
      assignment_id: ASG-9MW2HK5D
      …
    - key: docs
      assignment_id: ASG-2CR8FN6P
      depends_on: [ASG-4T7BQ1ZC, ASG-9MW2HK5D]
```

Una escritura, un `fsync`, un `os.replace`. O está todo o no está nada. No
existe ningún log en el que se pueda observar medio plan.

### 2. Los identificadores se resuelven **antes** de escribir el evento

La aplicación genera los `ASG-XXXXXXXX` y traduce cada `depends_on` de clave
planificada a identificador real. El evento ya los lleva resueltos.

Esto no es una comodidad: es la condición para que el proyector sea puro. Si el
proyector inventara identificadores, releer el mismo log dos veces produciría
dos historias distintas, y la proyección dejaría de ser una función del log.

### 3. La aprobación nombra una revisión concreta, y tiene que ser la última

```powershell
flowmarshal plan approve <task> --plan PLAN-7QK3M2XA --revision 2
```

`--revision` es obligatorio. Aprobar por `plan_id` a secas permitiría aprobar
sin leer una revisión que llegó desde la última vez que se miró. Si la revisión
indicada ya no es la última, se rechaza con `StalePlanRevisionError` y se dice
cuál lo es.

Además se verifica el digest al leer el artefacto: se aprueba lo que se vio, no
lo que haya en el fichero ahora ([ADR-0010](0010-immutable-plan-revisions.md)).

### 4. Los errores de validación no son anulables; los avisos sí, y a mano

- **ERROR** → la aprobación se rechaza. No hay flag que lo salte.
- **WARNING** → se rechaza salvo `--accept-warnings`, y el evento registra
  cuántos avisos se aceptaron.
- **INFO** → no bloquea nada.

Un flag capaz de forzar un ciclo de dependencias o dos dueños del mismo
directorio convertiría la validación en decoración.

### 5. Aprobar no crea ramas, worktrees ni procesos

Las asignaciones nacen `PENDING`. Preparar el workspace y arrancar el agente
siguen siendo pasos explícitos
([ADR-0009](0009-assignment-and-workspace-lifecycles.md)). Aprobar dice *quién
hace qué*; no lo empieza.

### 6. Un plan aprobado o rechazado queda congelado

No admite más revisiones. Para cambiar de idea se genera un plan nuevo, y el
anterior se conserva entero: por qué se descartó un reparto vale tanto como el
reparto.

## Alternativas consideradas

**`PLAN_APPROVED` + un `ASSIGNMENT_CREATED` por asignación** — La descrita
arriba. Descartada por el estado intermedio observable.

**Una transacción sobre el fichero de eventos** — Escribir las N líneas y hacer
un solo `fsync`. Descartada: el formato JSONL se lee línea a línea, y un lector
que se detenga a mitad vería exactamente el estado que queremos imposibilitar.

**Que el proyector genere los identificadores de forma determinista** (por
ejemplo, derivados del digest y la clave) — Tentador y sin duda reproducible.
Descartada: acopla el identificador al contenido del plan, de modo que dos
planes idénticos en tareas distintas colisionarían, y renombrar una clave
cambiaría el identificador de una asignación ya materializada.

## Consecuencias

**Positivas**

- No existe un estado en el que medio plan esté aprobado.
- El proyector sigue siendo puro y determinista.
- El evento es autosuficiente: reconstruye las asignaciones sin abrir un fichero.
- La aprobación es trazable hasta el byte exacto que se aprobó.

**Negativas**

- `PLAN_APPROVED` es el evento más grande del sistema. Por eso hay un tope de 24
  asignaciones por plan, que además es un límite sano de por sí.
- El payload duplica información que ya está en el artefacto de la revisión. Es
  duplicación deliberada: el log tiene que poder leerse solo.

**Neutras**

- `task assign` sigue existiendo para crear una asignación suelta sin plan. No
  todo trabajo necesita un reparto.
