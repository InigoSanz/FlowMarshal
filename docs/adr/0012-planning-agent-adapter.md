# ADR-0012 — Planificar es una capacidad aparte, con su propio contrato

- **Estado**: aceptada
- **Fecha**: 2026-08-07
- **Fase**: 4

## Contexto

Hasta la fase 3 un agente era dos cosas: algo que se puede **describir y sondear**
(`AgentAdapter`, fase 1) y algo que se puede **ejecutar** de forma dirigida
(`ExecutableAgentAdapter`, [ADR-0007](0007-executable-agent-adapter.md)).

La fase 4 necesita una tercera: **proponer cómo repartir una tarea**. Y no
coincide con las anteriores. Un CLI puede razonar muy bien sobre un reparto y ser
imposible de conducir sin terminal; otro puede ejecutarse perfectamente en modo
headless y no tener nada que decir sobre arquitectura. Meter `propose_plan` en
`AgentAdapter` obligaría a los cuatro adaptadores reales a implementar un método
que hoy ninguno puede cumplir, y a mentir con un `NotImplementedError`.

## Decisiones

### 1. `PlanningAgentAdapter` es un contrato independiente

```python
class PlanningAgentAdapter(AgentAdapter, ABC):
    async def propose_plan(self, request: PlanningRequest) -> PlanningResponse: ...
```

Tres capacidades ortogonales, y un agente puede tener una, dos o las tres:

| Contrato                 | Qué garantiza                        | Quién lo implementa (fase 4) |
| ------------------------ | ------------------------------------ | ---------------------------- |
| `AgentAdapter`           | metadatos y `probe`                  | los cinco                    |
| `ExecutableAgentAdapter` | `start`, checkpoints, `cancel`       | solo `fake`                  |
| `PlanningAgentAdapter`   | `propose_plan`                       | solo `fake`                  |

Quien necesita planificar hace `isinstance` y, si no, lanza
`AgentCannotPlanError` con una salida concreta: usar `--coordinator fake`,
importar un plan escrito a mano, o esperar a la fase 5.

### 2. El planificador es una opinión, no una autoridad

Lo que devuelve un planificador es un `PlanDocument`, y pasa por exactamente la
misma validación que un plan importado a mano. No hay ruta privilegiada.

Además, **no genera identificadores**. `plan_id`, `revision`, `created_at` y
`digest` los pone FlowMarshal ([ADR-0010](0010-immutable-plan-revisions.md)). Un
planificador que devolviera un `plan_id` estaría en posición de sobrescribir la
historia de otro plan.

Y si propone un plan para otra tarea, la propuesta se descarta entera.

### 3. El contexto que recibe está acotado por diseño

`PlanningContext` no es "el repositorio". Es una foto deliberadamente pequeña:

- El **inventario** sale de `git ls-files -z`, nunca de recorrer el disco. Lo
  ignorado por git, `.git`, la salida de compilación y lo que apunte fuera del
  repositorio quedan fuera sin ningún caso especial nuestro.
- Solo se **lee el contenido** de una lista blanca de manifiestos
  (`pyproject.toml`, `package.json`, `pom.xml`, `docker-compose.yml`,
  `.flowmarshal/*`…), con tope por fichero (64 KiB) y total (256 KiB). Lo que se
  recorta se registra como recortado.
- `.env`, `secrets.yaml`, `credentials.json` e `id_rsa` **no se leen nunca**,
  aunque estén versionados. Git ya excluye casi todos; un `.env` commiteado es
  demasiado frecuente para confiar solo en eso.
- Los enlaces simbólicos se rechazan: git versiona el enlace, y seguirlo podría
  leer un fichero de fuera del repositorio.

FlowMarshal **no lee el código fuente del proyecto**. Describe el repositorio; no
lo vuelca.

### 4. Todo lo recogido es entrada no confiable

Un fichero del repositorio puede contener instrucciones dirigidas a un agente.
Son contexto, no autoridad: no anulan las reglas de FlowMarshal, ni el contrato
de la tarea, ni la validación del plan. Está dicho en el módulo, en el modelo y
en [docs/planning-context.md](../planning-context.md).

### 5. Cada revisión guarda de qué contexto salió

Junto al artefacto se escribe `NNNN.context.yaml`: commit base, número de
ficheros versionados, tecnologías detectadas, qué ficheros se leyeron con su
digest, qué se recortó y con qué límites. **Procedencia, no contenido**: el plan
está en la revisión; esto explica contra qué se hizo.

## Alternativas consideradas

**`propose_plan` en `AgentAdapter`** — Un solo contrato, más simple de leer.
Descartada: obliga a cuatro adaptadores a declarar algo que no saben hacer.

**Un flag `can_plan` en `AgentCapabilities`** — Menos clases. Descartada: un
booleano no da tipos al método ni permite a mypy comprobar la llamada; volveríamos
a mirar dentro para decidir qué se puede invocar.

**Dar al planificador el repositorio entero** — Mejores propuestas, seguramente.
Descartada: enviar código fuente a un CLI externo es una decisión de privacidad
que no corresponde tomar por defecto, y el tamaño se vuelve ingobernable en
cuanto el repositorio es real.

## Consecuencias

**Positivas**

- Un agente declara lo que sabe hacer, sin fingir el resto.
- mypy comprueba en la frontera: sin `isinstance`, no hay `propose_plan`.
- El límite de lo que sale del repositorio está escrito y probado.
- Una revisión antigua se puede entender meses después.

**Negativas**

- Un tercer contrato que explicar, y tres jerarquías que mantener alineadas.
- Un planificador con contexto acotado propone peor que uno que lo ve todo.
- La lista blanca hay que mantenerla: un stack nuevo necesita su marcador.

**Neutras**

- En la fase 4 solo `fake` planifica, y su propuesta por defecto es
  deliberadamente simple: una asignación que hace todo. Su trabajo es que el
  flujo se pueda recorrer entero, no acertar con el reparto.
