# ADR-0007 — Separar `AgentAdapter` de `ExecutableAgentAdapter`

- **Estado**: aceptada
- **Fecha**: 2026-08-06
- **Fase**: 2

## Contexto

La fase 1 definió `AgentAdapter` con metadatos, capacidades declaradas y
`probe()`. Los cuatro adaptadores reales (`claude`, `codex`, `agent`, `agy`) lo
implementan, y `doctor` y `agent list` funcionan con ellos.

La fase 2 necesita **ejecutar** un agente: arrancarlo, pedirle una contribución
de checkpoint y cancelarlo. Pero solo el agente falso puede hacerlo todavía: la
ejecución real de los CLI llega en la fase 5.

El problema es dónde poner esos tres métodos.

## Alternativas consideradas

**Añadirlos a `AgentAdapter` y lanzar `NotImplementedError` en los reales** —
Descartada, y es la razón de que este ADR exista. Un adaptador que anuncia
`start()` y luego revienta es peor que uno que no lo anuncia:

- el fallo aparece en tiempo de ejecución, no al comprobar tipos;
- `isinstance` deja de significar nada útil;
- el mensaje de error habla de un método, no de lo que el usuario debería hacer;
- es exactamente el "placeholder que compila pero no tiene comportamiento" que
  las reglas de calidad del proyecto prohíben.

**Métodos opcionales con `hasattr`** — Funciona en Python y no se comprueba con
Mypy. Descartada: sustituye una garantía del sistema de tipos por una convención
que nadie hace cumplir.

**Una bandera en `AgentCapabilities`, p. ej. `executable: bool`** — Descartada:
la capacidad describe lo que el CLI sabe hacer; que FlowMarshal sepa *pilotarlo*
es una propiedad del adaptador, no del CLI. Además una bandera no cambia el tipo,
así que el código seguiría llamando a métodos que podrían no existir.

## Decisión

Dos contratos, uno más estrecho que el otro.

```python
class AgentAdapter(ABC):
    """Metadatos, capacidades y diagnóstico."""
    descriptor: AgentDescriptor
    async def probe(self) -> AgentProbeResult: ...


class ExecutableAgentAdapter(AgentAdapter, ABC):
    """Además, un agente que FlowMarshal sabe ejecutar."""
    async def start(self, request: AgentExecutionRequest) -> AgentExecution: ...
    async def create_checkpoint_contribution(
        self, execution: AgentExecution
    ) -> AgentCheckpointContribution: ...
    async def cancel(self, execution: AgentExecution) -> None: ...
```

En la fase 2 **solo `FakeAgentAdapter`** implementa el segundo. Los cuatro
adaptadores reales conservan intacta su superficie de fase 1.

Los llamantes estrechan el tipo explícitamente:

```python
adapter = registry.get(agent_id)
if not isinstance(adapter, ExecutableAgentAdapter):
    raise AgentNotExecutableError(agent_id)
```

Y el error dice qué hacer, no qué método falta:

```text
Agent 'claude' cannot be executed yet: FlowMarshal only drives the built-in
'fake' agent in this phase. Real agent execution arrives in phase 5.
Use '--agent fake' to exercise the task lifecycle.
```

### Las ejecuciones son valores, no manejadores

`AgentExecution` es un `dataclass(frozen=True)`, no un objeto vivo. Cada comando
de FlowMarshal es un proceso independiente: cuando corre `checkpoint create`, el
proceso que ejecutó `task start` terminó hace rato.

Por eso `create_checkpoint_contribution()` debe funcionar con una ejecución
**reconstruida desde la asignación persistida**, y así está escrito y probado.
La alternativa —un demonio que mantuviese ejecuciones vivas— es infraestructura
que la fase 2 no necesita.

### Qué es y qué no es el agente falso

`FakeAgentAdapter` es un doble de prueba de la **orquestación**, no un segundo
motor de flujo de trabajo. Registra lo que se le pide y lo devuelve. Puede
configurarse para fallar al arrancar, fallar al hacer checkpoint, tardar un poco
o hacerse pasar por otro agente (un relevo necesita dos), pero no toma
decisiones propias.

## Consecuencias

**Positivas**

- Mypy detecta en el editor un intento de ejecutar un agente no ejecutable.
- Los adaptadores reales no ganan código muerto mientras esperan a la fase 5.
- El mensaje de error orienta al usuario en lugar de describir un fallo interno.
- `doctor` y `agent list` siguen funcionando exactamente igual para los cuatro.

**Negativas**

- Los llamantes necesitan un `isinstance`. Son dos sitios, ambos centralizados
  en `TaskServices.executable_agent()`.
- Dos contratos que documentar en vez de uno.

**Neutras**

- En la fase 5, cada adaptador real pasa a heredar de `ExecutableAgentAdapter` a
  medida que se implementa. La migración es incremental, adaptador a adaptador,
  y el resto del sistema no cambia.
