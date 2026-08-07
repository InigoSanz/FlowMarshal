# Formato de un plan

El documento que describe cómo se reparte una tarea. Es lo que produce
`plan generate`, lo que se puede editar y volver a importar, y lo que se
almacena —ya con sus campos generados— como revisión inmutable.

Versión del esquema: **1**. Ver también
[`planning-lifecycle.md`](planning-lifecycle.md) y
[`path-ownership.md`](path-ownership.md).

---

## 1. Ejemplo completo

```yaml
schema_version: 1
task_id: FM-20260807-7QK3M2XA

coordinator_agent: fake
candidate_agents:
  - fake

strategy:
  summary: Separar la API del cliente web y documentar después
  execution_mode: HYBRID
  rationale: >-
    API y cliente viven en árboles distintos y no comparten ficheros, así que
    pueden hacerse a la vez. La documentación necesita que existan los dos.

assignments:
  - key: api
    agent: fake
    role: backend implementation
    goal: Exponer el endpoint de pedidos
    deliverables:
      - El endpoint y sus pruebas unitarias
    depends_on: []
    path_claims:
      - pattern: src/api/**
        mode: OWNER
      - pattern: docs/api.md
        mode: READ_ONLY
        note: Lo consulta para respetar el contrato publicado
    acceptance_criteria:
      - AC-001
    notes: null

  - key: web
    agent: fake
    role: frontend implementation
    goal: Consumir el endpoint desde el cliente
    deliverables:
      - La pantalla de pedidos
    path_claims:
      - pattern: src/web/**
        mode: OWNER
    acceptance_criteria:
      - AC-002

  - key: docs
    agent: fake
    role: documentation
    goal: Documentar el endpoint y la pantalla
    deliverables:
      - docs/api.md actualizado
    depends_on:
      - api
      - web
    path_claims:
      - pattern: docs/**
        mode: OWNER

integration:
  strategy: MERGE
  order:
    - api
    - web
    - docs
  notes: null

verification:
  required_checks:
    - tests
  assignment_checks:
    api:
      - tests
    web:
      - tests

risks:
  - severity: LOW
    description: Los dos árboles pueden acabar discrepando sobre el payload
    mitigation: La asignación de documentación lee ambos antes de escribir

assumptions:
  - API y cliente se desarrollan en el mismo repositorio
```

---

## 2. Campos de nivel superior

| Campo | Tipo | Obligatorio | Notas |
| --- | --- | --- | --- |
| `schema_version` | entero | no (1) | Otra versión se rechaza al leer |
| `task_id` | texto | **sí** | Debe coincidir con la tarea que se planifica |
| `coordinator_agent` | texto | no | Quién propuso el plan |
| `candidate_agents` | lista | no | Máx. 12. Si está, todo `agent` debe estar aquí |
| `strategy` | objeto | **sí** | Ver abajo |
| `assignments` | lista | **sí** | De 1 a 24 |
| `integration` | objeto | no | Por defecto `MERGE` sin orden |
| `verification` | objeto | no | Por defecto sin checks |
| `risks` | lista | no | Máx. 40 |
| `assumptions` | lista | no | Máx. 40 |

### Campos que FlowMarshal genera siempre

`plan_id`, `revision`, `created_at` y `digest` **se aceptan y se ignoran**. Están
permitidos para que la salida de `plan show` se pueda editar y reimportar sin
tener que limpiarla; FlowMarshal los asigna él. Confiar en un `plan_id` de un
fichero permitiría que una importación sobrescribiera la historia de otro plan
([ADR-0010](adr/0010-immutable-plan-revisions.md)).

Cualquier **otro** campo desconocido es un error: un `strategyy` mal escrito se
rechaza en vez de perderse en silencio.

---

## 3. `strategy`

| Campo | Tipo | Notas |
| --- | --- | --- |
| `summary` | texto | Obligatorio, máx. 2000 |
| `execution_mode` | enum | `SINGLE`, `SEQUENTIAL`, `PARALLEL`, `HYBRID` |
| `rationale` | texto | Opcional |

El modo se compara con el grafo real:

| Modo | Qué afirma | Si no encaja |
| --- | --- | --- |
| `SINGLE` | Una sola asignación | **ERROR** si hay más de una |
| `PARALLEL` | Nadie espera a nadie | WARNING si las dependencias fuerzan niveles |
| `SEQUENTIAL` | Un total orden | WARNING si podrían solaparse |
| `HYBRID` | Niveles | Nunca discrepa |

---

## 4. `assignments[]`

| Campo | Tipo | Notas |
| --- | --- | --- |
| `key` | texto | **Obligatorio**. `[a-z0-9][a-z0-9-]*`, máx. 40, único en el plan |
| `agent` | texto | **Obligatorio**. Debe estar registrado |
| `role` | texto | **Obligatorio**. Se usa para decidir si es implementación o documentación |
| `goal` | texto | **Obligatorio**. Qué tiene que conseguir |
| `deliverables` | lista | Qué produce. Vacío ⇒ WARNING |
| `depends_on` | lista de `key` | No puede incluirse a sí misma ni repetir |
| `path_claims` | lista | Ver [`path-ownership.md`](path-ownership.md) |
| `acceptance_criteria` | lista de `AC-NNN` | Qué criterios de la tarea cubre |
| `notes` | texto | Opcional |

La `key` es un identificador estable y legible, **no un índice**: reordenar el
plan no debe repuntar una dependencia en silencio. Al aprobar, cada `key` se
traduce a un `ASG-XXXXXXXX` real y las dependencias con ella.

### Los identificadores de criterio

Salen de la posición en `acceptance_criteria` de la tarea: el primero es
`AC-001`, el segundo `AC-002`, y así. Se derivan en vez de guardarse porque
`task.yaml` los tiene como lista simple y la fase 4 no reescribe contratos de
fases anteriores.

```powershell
flowmarshal plan show <task> --plan <plan>
```

muestra la correspondencia entre identificador, texto y quién lo cubre.

---

## 5. `integration`

| Campo | Tipo | Notas |
| --- | --- | --- |
| `strategy` | enum | `MERGE`, `CHERRY_PICK`, `MANUAL` |
| `order` | lista de `key` | Sin repetidos, coherente con las dependencias |
| `notes` | texto | Obligatorio de facto con `MANUAL` (si no, WARNING) |

Se declara ahora y **se ejecuta en la fase 7**. La fase 4 solo comprueba que lo
que promete sea posible: aquí no se fusiona nada.

Prometer resolución automática de conflictos en `notes` produce un WARNING:
FlowMarshal **nunca** lo hace, y un plan no debería decir lo contrario.

---

## 6. `verification`

| Campo | Tipo | Notas |
| --- | --- | --- |
| `required_checks` | lista | Checks que prueban la tarea entera |
| `assignment_checks` | mapa `key` → lista | Checks por asignación |

Los nombres tienen que existir en `.flowmarshal/verification.yaml`; si no, es un
**ERROR**. Nombrar checks sin que el proyecto tenga suite también lo es. No
declarar ninguna verificación final es un WARNING: completar dependería de lo que
los agentes digan de sí mismos.

Los comandos **no se ejecutan en la fase 4**. Solo se leen los nombres.

---

## 7. `risks[]` y `assumptions[]`

```yaml
risks:
  - severity: MEDIUM        # LOW | MEDIUM | HIGH
    description: …
    mitigation: …           # opcional

assumptions:
  - Texto libre
```

No afectan a la validación. Existen porque un plan que no dice qué asume es un
plan que no se puede discutir.

---

## 8. Límites

| Límite | Valor | Por qué |
| --- | --- | --- |
| Asignaciones por plan | 24 | Más que eso no es un plan, es una lista de deseos; y mantiene `PLAN_APPROVED` a un tamaño razonable |
| Agentes candidatos | 12 | |
| Longitud de un texto | 2000 | |
| Elementos de una lista | 40 | |
| Longitud de un patrón de ruta | 240 | Presupuesto de `MAX_PATH` en Windows |
| Tamaño del fichero al importar | 512 KiB | |
| Anidamiento del YAML | 24 niveles | Una bomba YAML no es un plan |

---

## 9. Escribir un plan a mano

```powershell
flowmarshal plan show <task> --plan <plan> > plan.yaml   # punto de partida
notepad plan.yaml
flowmarshal plan import <task> --file plan.yaml
```

o, sobre un plan existente:

```powershell
flowmarshal plan revise <task> --plan <plan> --file plan.yaml --reason "Dividir por capas"
```

Importar **nunca aprueba**. Un plan escrito a mano pasa exactamente por la misma
validación que uno generado: no hay ruta privilegiada.
