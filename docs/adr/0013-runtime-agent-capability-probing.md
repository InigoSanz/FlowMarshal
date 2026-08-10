# ADR-0013 — Las capacidades se observan, no se presuponen

- **Estado**: aceptada
- **Fecha**: 2026-08-07
- **Fase**: 5

## Contexto

Hasta la fase 4, lo que un agente sabía hacer era una **declaración**:
`agents.claude.capabilities` en la configuración, con valores por defecto en el
adaptador. Bastaba porque nadie los usaba para decidir nada: producían una
columna en una tabla.

En la fase 5 una capacidad decide si FlowMarshal lanza un proceso, con qué
argumentos y cómo lee la respuesta. Y ahí una declaración equivocada deja de ser
cosmética:

- Un `--output-format stream-json` que esta versión no tiene convierte la
  ejecución en un error de argumentos.
- Un `--resume` inexistente rompe la continuación de una asignación.
- Peor: creer que un CLI tiene un modo de escritura acotado cuando no lo tiene
  lleva a buscar otra forma de escribir, y la única disponible suele ser
  desactivar sus protecciones.

Además, estas CLIs cambian rápido. El `codex` instalado hoy emite eventos con la
forma `{"msg": {...}}`; otra versión los emite planos. Ninguna documentación
externa describe con fiabilidad lo que hay **en esta máquina**.

## Decisiones

### 1. La fuente primaria es el binario instalado

```text
<executable> --version
<executable> --help
```

Dos comandos no agentivos: no envían prompt, no consumen cuota, no leen
credenciales. `agent probe` los ejecuta y deriva de su salida una
`AgentRuntimeCapabilities`.

### 2. Tres respuestas, no dos

`CapabilitySupport` es `SUPPORTED`, `UNSUPPORTED` o `UNKNOWN`, y **`UNKNOWN`
nunca se trata como soportado**. Un CLI que no responde a `--help` no es un CLI
del que se pueda deducir nada optimista: se marca `INTERACTIVE_REQUIRED` y se
queda a la espera de la fase 6.

Es la misma disciplina que el análisis de rutas de la fase 4
([ADR-0010](0010-immutable-plan-revisions.md) y `path-ownership.md`): decir "no
lo sé" es una respuesta legítima, y silenciarla es lo peligroso.

### 3. Cuando configuración y sonda discrepan, gana la sonda

La configuración describe **intención**; la sonda describe **realidad**. Si el
usuario declara `structured_output: true` y el binario no documenta la opción,
FlowMarshal actúa según el binario y anota la discrepancia en las notas de la
matriz, que `agent probe` muestra.

No se hace lo contrario —elevar la observación para que encaje con lo
declarado— porque el resultado sería un fallo en tiempo de ejecución en vez de
un mensaje claro.

### 4. La evidencia se guarda y se puede citar

Cada conclusión lleva un `AgentProbeEvidence` acotado con el fragmento de ayuda
que la respalda. `agent probe --evidence` lo muestra. Un usuario que discrepa
puede ejecutar el mismo comando y leer la misma línea.

No se guardan tokens, cookies, variables de entorno ni rutas ajenas al
ejecutable resuelto.

### 5. Cada proveedor interpreta su propia ayuda

`ClaudeAgentAdapter` busca `--permission-mode` y sus valores; `CodexAgentAdapter`
busca `--sandbox` y los suyos. Para las CLIs que FlowMarshal no puede inspeccionar
en esta máquina (`cursor`, `antigravity`) la detección es **declarativa**: una
lista de flags candidatos (`FlagMarkers`) que es más fácil de auditar y de
corregir que una función con ramas.

### 6. Se sondea una vez por comando

`AgentCapabilityService` cachea durante la invocación. Un `run` que arranca
cuatro agentes no lanza ocho subprocesos para aprender lo mismo cuatro veces.

## Alternativas consideradas

**Fijar las capacidades por versión** (una tabla `claude >= 2.1 ⇒ stream-json`).
Descartada: obliga a publicar una versión de FlowMarshal cada vez que un
proveedor cambia un flag, y falla en silencio con builds internas o parcheadas.

**Preguntar al agente qué sabe hacer**, con un prompt. Descartada: consume cuota
para obtener algo que `--help` da gratis, y la respuesta sería una afirmación del
modelo, no del binario.

**Confiar en la configuración**. Es lo que hacía la fase 1, y es exactamente lo
que esta ADR corrige.

## Consecuencias

**Positivas**

- FlowMarshal se adapta a la versión instalada sin cambios de código.
- Una capacidad ausente produce un mensaje claro, no un error de argumentos.
- La matriz es auditable: cada celda tiene su evidencia.
- La sonda es gratis, así que se puede ejecutar siempre.

**Negativas**

- Depende del texto de ayuda, que no es una API. Un cambio de redacción puede
  hacer que una capacidad pase a `UNSUPPORTED`; el efecto es conservador (se
  deja de usar), no peligroso.
- Dos procesos más por agente y por comando.
- La detección por marcadores de `cursor` y `antigravity` está escrita sin poder
  verificarla contra el binario real, y se dice así en su módulo.

**Neutras**

- La configuración de capacidades sigue existiendo: ahora es una declaración de
  intención que la sonda puede contradecir.
