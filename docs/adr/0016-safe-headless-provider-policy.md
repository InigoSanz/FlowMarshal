# ADR-0016 — Antes `INTERACTIVE_REQUIRED` que bajar las defensas de un proveedor

- **Estado**: aceptada
- **Fecha**: 2026-08-07
- **Fase**: 5

## Contexto

Todos los CLIs de agente traen una salida de emergencia. Un solo flag que apaga
las confirmaciones, el sandbox, o los dos:

```text
claude --dangerously-skip-permissions
codex  --dangerously-bypass-approvals-and-sandbox
codex  --sandbox danger-full-access
otros  --force, --yolo, --auto-approve-all
```

Existen por una razón legítima: entornos aislados por otra cosa —un contenedor
desechable, una VM sin red— donde la protección la pone el entorno y la del CLI
solo estorba.

FlowMarshal no es ese entorno. Corre en la máquina del usuario, sobre su
repositorio, con sus credenciales en las variables de entorno y su cuenta
autenticada. Y la fase 5 tiene una tentación evidente: sin uno de esos flags,
alguno de los cuatro proveedores no puede modificar código de forma
no interactiva, y la tabla de capacidades queda con huecos.

La pregunta es qué hacer con esos huecos.

## Decisiones

### 1. FlowMarshal no emite ninguno de esos flags. Nunca

`agents/safety.py` los enumera, y `assert_no_forbidden_flags` comprueba cada
invocación construida antes de que llegue al sistema operativo. Hay un test que
recorre los constructores de los proveedores cuya ayuda **sí documenta** un flag
de bypass y verifica que la invocación no lo contiene.

No es configurable. Un ajuste `allow_dangerous_flags: true` sería exactamente la
misma decisión, tomada por defecto en la primera vez que algo no funcione.

### 2. Cuatro niveles, y solo uno permite escribir

```text
SAFE_HEADLESS         puede editar ficheros, acotado al workspace
READ_ONLY_HEADLESS    puede responder, no puede modificar
INTERACTIVE_REQUIRED  instalado, pero automatizarlo con seguridad exige terminal
UNAVAILABLE           no instalado, deshabilitado o inservible
```

`SAFE_HEADLESS` se concede solo cuando la sonda encuentra un modo de escritura
**acotado**: `--permission-mode acceptEdits` en Claude Code, que acepta ediciones
sin apagar su sistema de permisos; `--sandbox workspace-write` en Codex, que
confina las escrituras al directorio de trabajo.

### 3. Un hueco en la tabla es un resultado, no un fallo

Si un CLI solo puede escribir apagando sus protecciones, el adaptador informa
`READ_ONLY_HEADLESS` o `INTERACTIVE_REQUIRED`: ese agente **no implementa** hasta
la fase 6. Lo que sí pueda hacer entretanto no lo concede este nivel, lo decide
la sonda ([ADR-0013](0013-runtime-agent-capability-probing.md)): planificar exige
además que se observe la capacidad `planning`, y un CLI que no está instalado es
`UNAVAILABLE` y no hace nada.

No hace falta que los cuatro proveedores sean ejecutables. Es preferible que uno
o varios no lo sean a que FlowMarshal desarme sus defensas para rellenar una
columna.

### 4. La planificación siempre es de solo lectura

Un turno de planificación no necesita escribir nada, así que se construye con
`--permission-mode plan` o `--sandbox read-only`, y el modelo de invocación
rechaza en validación una invocación de planificación con nivel de escritura. Un
proveedor que solo pudiera planificar escribiendo no planifica.

### 5. El worktree es la frontera real; los path claims son revisión

El aislamiento de verdad lo da el worktree por asignación
([ADR-0008](0008-git-worktrees-as-isolation-boundary.md)): un agente trabaja
sobre una copia y nunca sobre el checkout del usuario. La comprobación de
alcance posterior (`docs/provider-safety.md`) es **revisión**, no contención: no
revierte nada, informa y bloquea la aceptación hasta que una persona lo confirme.

Conviene no confundirlas. Un glob de planificación no es un sandbox, y presentarlo
como tal daría una falsa sensación de seguridad.

## Alternativas consideradas

**Usar el flag y avisar por consola** — Un aviso amarillo antes de desactivar el
sistema de permisos de una herramienta que corre con las credenciales del
usuario. Descartada: nadie lee el aviso la segunda vez, y el riesgo no lo asume
quien lo escribió.

**Usarlo solo dentro del worktree** — Suena acotado, y no lo es: esos flags
afectan a lo que el agente puede *ejecutar*, no solo a dónde puede escribir. Un
comando sin aprobación puede tocar cualquier cosa a la que llegue el usuario.

**Hacerlo configurable** — Trasladar la decisión al usuario. Descartada: el
valor por defecto de un producto *es* la decisión del producto, y el resto del
tiempo la opción se activa copiando una respuesta de un foro.

**Envolver al agente en un contenedor** — La respuesta correcta a largo plazo, y
demasiado grande para esta fase. Queda anotada en el backlog.

## Consecuencias

**Positivas**

- FlowMarshal no reduce la seguridad de las herramientas que coordina.
- La razón de cada hueco se explica en `agent probe`, con su evidencia.
- Si un proveedor añade un modo acotado, basta con añadir el flag a su lista de
  marcadores: la política no cambia.

**Negativas**

- Menos proveedores ejecutables de los que el usuario podría esperar, y cuáles
  depende de cada máquina: lo dice `flowmarshal agent probe`, no esta decisión.
  Durante la fase 5 se validó contra dos CLIs instalados que sí ofrecían un modo
  acotado.
- La fase 6 pasa a ser necesaria para implementar con un proveedor que solo
  escriba mediante bypass, no solo cómoda.

**Neutras**

- Los flags prohibidos siguen existiendo en las CLIs. Quien quiera usarlos puede
  hacerlo a mano, con conocimiento de causa. Lo que no hace FlowMarshal es
  usarlos en su nombre.
