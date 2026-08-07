# Ciclo de vida de un plan

Cómo FlowMarshal propone un reparto de trabajo, lo revisa, lo aprueba y lo
convierte en asignaciones. Refleja lo implementado en la **fase 4**.

Decisiones de fondo:
[ADR-0010](adr/0010-immutable-plan-revisions.md),
[ADR-0011](adr/0011-plan-approval-as-aggregate-event.md) y
[ADR-0012](adr/0012-planning-agent-adapter.md).
Formato del documento: [`plan-schema.md`](plan-schema.md).

---

## 1. Un plan es una propuesta

Mientras un plan no se apruebe, **no existe nada más que un documento**:

- ninguna asignación,
- ninguna rama,
- ningún worktree,
- ningún proceso,
- ningún fichero del repositorio tocado.

Generar un plan es barato y descartarlo no cuesta nada. Aprobarlo es el paso que
convierte una opinión en trabajo, y por eso es explícito, nombra una revisión
concreta y pide confirmación.

---

## 2. El flujo

```text
flowmarshal plan generate <task> --coordinator fake
        │  PLAN_PROPOSED                    revisión 1, digest sha256:…
        ▼
   plan PROPOSED               un documento validado, nada materializado
        │
        │  (el usuario lee, edita el YAML, pide otra propuesta)
        │
flowmarshal plan revise <task> --plan <plan> --file plan.yaml --reason "…"
flowmarshal plan regenerate <task> --plan <plan>
        │  PLAN_REVISED                     revisión 2, digest distinto
        ▼
   plan PROPOSED               la revisión 1 sigue intacta en disco
        │
flowmarshal plan approve <task> --plan <plan> --revision 2 --yes
        │  PLAN_APPROVED                    todas las asignaciones, un evento
        ▼
   plan APPROVED               N asignaciones PENDING, congelado
        │
flowmarshal workspace prepare <task> --assignment <asg>
flowmarshal task start <task> --assignment <asg>
```

O, si no interesa:

```powershell
flowmarshal plan reject <task> --plan <plan> --reason "Prefiero dividir por capas"
```

Rechazar **no borra nada**. Las revisiones se conservan enteras: por qué se
descartó un reparto vale tanto como el reparto.

---

## 3. Estados de un plan

| Estado | Significado | ¿Admite revisiones? |
| --- | --- | --- |
| `PROPOSED` | Tiene revisiones, ninguna aprobada | Sí |
| `APPROVED` | Una revisión aprobada y materializada | No |
| `REJECTED` | Descartado, con motivo | No |
| `SUPERSEDED` | Reemplazado por otro plan de la misma tarea | No |

Los tres últimos están **congelados**. Cambiar de idea significa un plan nuevo,
no reescribir uno cerrado.

---

## 4. Revisiones

Cada revisión es un fichero que se escribe **una vez** y no se toca nunca más:

```text
%LOCALAPPDATA%\FlowMarshal\tasks\<task-id>\plans\PLAN-7QK3M2XA\
  plan.yaml                    resumen legible (sí se regenera)
  revisions\0001.yaml          inmutable
  revisions\0001.context.yaml  de qué contexto salió
  revisions\0002.yaml          inmutable
  revisions\0002.context.yaml
```

El digest es SHA-256 **de los bytes exactos del fichero**, así que se comprueba
sin FlowMarshal:

```powershell
Get-FileHash .\revisions\0002.yaml -Algorithm SHA256
```

Al leer una revisión se verifica el digest. Si alguien editó el YAML a mano
después de registrarlo, FlowMarshal lo dice en vez de mostrarlo como si fuera el
plan:

```text
Error: Revision 2 of plan PLAN-7QK3M2XA no longer matches the digest recorded
when it was proposed. The artefact was edited outside FlowMarshal.
```

Si el evento no se puede escribir después del artefacto, el artefacto se borra:
una revisión que nadie registró no debe quedarse por ahí pareciendo real.

---

## 5. Validación

Cada revisión se valida al registrarse y **otra vez** al aprobarse. Tres
severidades, y la diferencia entre ellas es la que decide qué se puede aprobar:

| Severidad | Significado | Efecto sobre la aprobación |
| --- | --- | --- |
| `ERROR` | El plan describe algo que no puede funcionar | Se rechaza. **No hay flag que lo salte** |
| `WARNING` | El plan es viable pero discutible | Se rechaza salvo `--accept-warnings` |
| `INFO` | Merece leerse | No bloquea nada |

Lo que se comprueba, por grupos:

**Estructura** — versión del esquema, que el plan sea de esta tarea, que los
agentes existan y estén entre los candidatos, que cada asignación diga qué
entrega.

**Dependencias** — que no haya ciclos, que no se referencie una clave
inexistente, y qué niveles paralelizables resultan.

**Rutas** — si dos asignaciones podrían editar los mismos ficheros. Ver
[`path-ownership.md`](path-ownership.md).

**Cobertura** — que cada criterio de aceptación (`AC-001`, `AC-002`…) sea trabajo
de alguien, que nadie referencie un criterio que la tarea no define, y que un
criterio no esté cubierto solo por documentación.

**Verificación** — que los checks nombrados existan en
`.flowmarshal/verification.yaml`, que haya alguna verificación final y que las
asignaciones que cambian el producto declaren la suya. Nada se ejecuta aquí: la
fase 7 es quien ejecuta.

**Integración** — que el orden declarado sea posible y no integre algo antes que
aquello de lo que depende. Nada se fusiona aquí.

**Coherencia** — si el modo declarado (`SINGLE`, `SEQUENTIAL`, `PARALLEL`,
`HYBRID`) concuerda con el grafo real, si un agente carga con demasiado, y si hay
más implementadores que ámbitos independientes.

```powershell
flowmarshal plan validate <task> --plan <plan>          # sale 1 si hay errores
flowmarshal plan validate <task> --plan <plan> --strict # los avisos también fallan
```

---

## 6. Aprobación

```powershell
flowmarshal plan approve <task> --plan PLAN-7QK3M2XA --revision 2 --yes
```

`--revision` es **obligatorio y debe ser la última**. Aprobar por `plan_id` a
secas permitiría aprobar sin leer una revisión que llegó desde la última vez que
se miró.

Antes de aplicar nada se muestra qué va a pasar:

```text
About to approve PLAN-7QK3M2XA revision 2
  digest       1f0cbb4a9d21
  assignments  3
  agents       fake
  levels       2
Level 0
  api [fake]
  web [fake]
Level 1
  docs [fake]
```

Y al aplicarlo, **un solo evento** crea las tres asignaciones. No existe ningún
estado en el que medio plan esté aprobado
([ADR-0011](adr/0011-plan-approval-as-aggregate-event.md)).

Las claves planificadas (`api`, `web`, `docs`) se traducen a identificadores
reales, y las dependencias con ellas:

```text
 Assignment     Key    Agent   Depends on
 ────────────────────────────────────────────────────────────
 ASG-4T7BQ1ZC   api    fake    -
 ASG-9MW2HK5D   web    fake    -
 ASG-2CR8FN6P   docs   fake    ASG-4T7BQ1ZC, ASG-9MW2HK5D
```

Las asignaciones nacen `PENDING`: **aprobar no crea ramas ni worktrees ni
arranca a nadie**.

---

## 7. Preparación (readiness)

Si una asignación puede empezar es una pregunta sobre el estado **actual** de sus
dependencias, así que se calcula, no se guarda. Una respuesta cacheada se
quedaría obsoleta en cuanto una dependencia se moviera.

| Readiness | Qué falta |
| --- | --- |
| `READY_TO_START` | Nada |
| `WAITING_FOR_DEPENDENCIES` | Alguna dependencia no ha completado |
| `NOT_PREPARED` | No tiene workspace todavía |
| `ALREADY_RUNNING` | Ya hay una ejecución en marcha |
| `TERMINAL` | Completada, fallida, relevada o cancelada |

Solo `COMPLETED` satisface una dependencia. `HANDED_OFF` significa que el trabajo
cambió de manos, no que esté hecho.

```powershell
flowmarshal task assignments <task>
```

```text
 Assignment     Key    Agent   Status    Readiness                  Workspace
 ─────────────────────────────────────────────────────────────────────────────
 ASG-4T7BQ1ZC   api    fake    RUNNING   ALREADY_RUNNING            WS-J5P4V136
 ASG-9MW2HK5D   web    fake    PENDING   NOT_PREPARED               -
 ASG-2CR8FN6P   docs   fake    PENDING   WAITING_FOR_DEPENDENCIES   -
   ASG-2CR8FN6P waits for ASG-4T7BQ1ZC (RUNNING), ASG-9MW2HK5D (PENDING)
```

El workspace de una asignación bloqueada **sí** se puede preparar por adelantado.
Arrancar el agente, no: `task start` lo rechaza mientras falte alguna
dependencia.

---

## 8. Completar trabajo en la fase 4

```powershell
flowmarshal task complete-assignment <task> --assignment <asg> --summary "Endpoint listo"
```

Es una herramienta de desarrollo, no una funcionalidad, y está **limitada al
agente `fake`**. Dejar que alguien declare terminado el trabajo de un agente real
sin pruebas rompería la única regla que justifica el producto: **terminar se
demuestra, no se afirma**. Desde la fase 5, completar viene de la verificación.

Al completar, se informa de qué desbloqueó:

```text
Completed ASG-9MW2HK5D (fake)
  summary     Pantalla lista
  unblocked   ASG-2CR8FN6P
```

---

## 9. Eventos de la fase 4

| Evento | Cuándo | Qué materializa |
| --- | --- | --- |
| `PLAN_PROPOSED` | `plan generate`, `plan import` | Nada |
| `PLAN_REVISED` | `plan revise`, `plan regenerate` | Nada |
| `PLAN_APPROVED` | `plan approve` | **Todas** las asignaciones |
| `PLAN_REJECTED` | `plan reject` | Nada |
| `ASSIGNMENT_COMPLETED` | `task complete-assignment` | Cierra una asignación |

Como todo lo demás, el log es la verdad y `state.yaml` una caché regenerable:

```powershell
flowmarshal task rebuild-state <task> --check
```

---

## 10. Comandos

```powershell
flowmarshal plan generate <task> [--coordinator fake] [--agent X]... [--agents all]
                                 [--mode HYBRID] [--max-assignments N]
flowmarshal plan import   <task> --file plan.yaml
flowmarshal plan list     <task>
flowmarshal plan show     <task> --plan <plan> [--revision N]
flowmarshal plan validate <task> --plan <plan> [--revision N] [--strict]
flowmarshal plan revise   <task> --plan <plan> --file plan.yaml --reason "…"
flowmarshal plan regenerate <task> --plan <plan> [--coordinator X] [--reason "…"]
flowmarshal plan approve  <task> --plan <plan> --revision N [--yes] [--accept-warnings]
flowmarshal plan reject   <task> --plan <plan> --reason "…"
flowmarshal plan graph    <task> --plan <plan> [--revision N]

flowmarshal task assignments        <task>
flowmarshal task complete-assignment <task> --assignment <asg> --summary "…" [--checkpoint]
```

`--agents all` y `--agent` no se pueden combinar: son dos formas distintas de
decidir los candidatos y aceptar ambas obligaría a inventar una precedencia.
