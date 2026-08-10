# Ciclo de vida de una ejecución

Una **asignación** es el trabajo que se le ha dado a un agente. Una **ejecución**
es un proceso concreto lanzado para hacerlo. No son lo mismo, y la fase 5 deja de
tratarlos como si lo fueran ([ADR-0014](adr/0014-managed-agent-execution.md)).

---

## 1. Por qué son dos cosas

Una asignación puede necesitar varios turnos: el agente preguntó algo, se quedó
sin cuota, o el desarrollador quiere otra cosa. Cada turno es un proceso con su
PID, su código de salida, su sesión y sus logs.

| | Asignación | Ejecución |
| --- | --- | --- |
| Qué es | El trabajo asignado | Un proceso lanzado para hacerlo |
| Identificador | `ASG-XXXXXXXX` | `EXEC-XXXXXXXX` |
| Cuántas | Una por reparto | Varias por asignación |
| La cierra | Una persona (fase 5) o la verificación (fase 7) | El proceso, al terminar |

Los identificadores de las fases 2 a 4 usan el prefijo `EXE-`. Se siguen leyendo;
nada nuevo los genera.

---

## 2. Estados de una ejecución

| Estado | Qué pasó |
| --- | --- |
| `STARTING` | Registrada, proceso aún sin confirmar |
| `RUNNING` | En marcha |
| `SUCCEEDED` | El turno terminó limpio. **No** dice que el trabajo esté bien |
| `NEEDS_INPUT` | El agente paró a preguntar |
| `BLOCKED_QUOTA` | El proveedor informó de un límite de uso |
| `BLOCKED_PERMISSION` | Falta autenticación, o rechazó una acción |
| `TIMED_OUT` | No terminó dentro del plazo |
| `INTERRUPTED` | Ctrl+C, o FlowMarshal parándolo |
| `FAILED` | Cualquier otro final malo |

### Cómo se traduce a la asignación

```text
execution SUCCEEDED           → assignment WAITING_FOR_USER
execution NEEDS_INPUT         → assignment WAITING_FOR_USER
execution BLOCKED_QUOTA       → assignment BLOCKED_QUOTA
execution BLOCKED_PERMISSION  → assignment BLOCKED
execution TIMED_OUT           → assignment BLOCKED
execution INTERRUPTED         → assignment BLOCKED
execution FAILED              → assignment FAILED
```

La primera línea es la regla que sostiene la fase: **un proceso que sale con 0
deja la asignación esperando a una persona, nunca `COMPLETED`**.

Solo `AGENT_EXECUTION_FINISHED` mueve el estado de una asignación. Hay
exactamente un sitio donde eso puede ocurrir.

---

## 3. Cómo se decide el resultado

Por orden, y el orden es el diseño:

1. **Cancelación y timeout ganan.** Son hechos sobre el proceso, no opiniones
   sobre su salida.
2. **Después, lo que dijo el proveedor**, para lo que solo él sabe: cuota, sesión
   caducada, permiso denegado. Los patrones son configurables y se comparan sin
   distinguir mayúsculas.
3. **Por último, el código de salida**, que es la señal más gruesa.

Un evento de error **no decide por sí solo**. Los agentes informan de errores que
luego arreglan —un comando que falla, un fichero que no existe—, y tratar la
línea más alarmante del stream como fatal haría fracasar ejecuciones que
salieron bien.

Un caso concreto: si se esperaba salida estructurada, no llegó el evento
terminal y hubo líneas ilegibles, el resultado es `FAILED` **diciendo que los
ficheros siguen en el workspace**. La ejecución no se pierde: el agente pudo
hacer cambios válidos aunque su resumen final fuera inválido.

---

## 4. El sobre final

Al prompt se le pide que termine con un bloque:

```json
{
  "status": "completed",
  "summary": "...",
  "completed": [],
  "pending": [],
  "questions": [],
  "commands_run": []
}
```

**Es información que aporta el agente, no una fuente de verdad.** FlowMarshal lo
contrasta con Git, el código de salida, el workspace, el checkpoint y el stream
de eventos. Si no se puede parsear, la ejecución no se descarta.

`result.yaml` mantiene las dos cosas separadas y etiquetadas:

```yaml
status: SUCCEEDED           # lo que concluyó FlowMarshal
outcome: SUCCESS
flowmarshal:
  detail: ""
  malformed_event_lines: 0
agent_report:               # lo que dijo el agente
  status: completed
  summary: "Added the orders endpoint"
scope:                      # lo que FlowMarshal comprobó
  findings: [...]
```

---

## 5. Continuar, relevar, aceptar

**Continuar** — otro turno del mismo agente sobre la misma asignación:

```powershell
flowmarshal task continue-assignment <task> --assignment <asg> --message "Usa la alternativa B"
```

Si el proveedor sabe reanudar su sesión y hay un id válido, se reanuda. Si no,
empieza una nueva con la tarea, el estado de Git, el último checkpoint y tu
mensaje. FlowMarshal solo usa identificadores de sesión que el propio CLI
imprimió: no lee bases de datos ni ficheros internos del proveedor.

**Relevar** — otro agente, asignación nueva, **mismo workspace y misma rama**:

```powershell
flowmarshal handoff <task> --from-assignment <asg> --to-agent codex
```

El briefing del entrante incluye el estado real del worktree y dice
explícitamente: *do not trust the previous agent's summary without inspecting the
actual workspace*. Una sesión nativa nunca se convierte en la de otro proveedor:
un relevo entre proveedores empieza sesión nueva.

**Aceptar** — la persona da por bueno el trabajo:

```powershell
flowmarshal task accept-assignment <task> --assignment <asg>
```

Muestra el diff, la ejecución y los avisos de alcance; captura un checkpoint; y
registra `ASSIGNMENT_COMPLETED` con la nota
*human acceptance; automated verification is not implemented until phase 7*.

Se **rechaza** si la última ejecución no terminó limpia (`NEEDS_INPUT`,
`BLOCKED_QUOTA`, `FAILED`, `TIMED_OUT`), y también si el agente salió de su
alcance, hasta que se confirme con `--accept-scope-warnings`.

---

## 6. Inspección

```powershell
flowmarshal execution list <task>
flowmarshal execution list <task> --assignment ASG-XXXXXXXX
flowmarshal execution show <task> --execution EXEC-XXXXXXXX --tail 40

flowmarshal logs <task> --assignment ASG-XXXXXXXX --stream stdout --limit 50
flowmarshal logs <task> --execution EXEC-XXXXXXXX --stream events
flowmarshal logs <task>                       # el historial de la tarea
```

Sin `--assignment` ni `--execution`, `logs` lee el **historial canónico** de la
tarea: ciclo de vida, no transcripciones. Con ellos lee lo que el agente imprimió
de verdad. Son dos cosas distintas y se mantienen separadas a propósito.

`--follow` sigue sin existir: engancharse a un agente vivo es la fase 6.

---

## 7. Recuperación tras un crash

Si FlowMarshal muere con ejecuciones en marcha, el log las sigue llamando
`RUNNING`. No está mintiendo: es lo último que se supo.

```powershell
flowmarshal execution reconcile <task> --check    # sale 1 si hay que reparar
flowmarshal execution reconcile <task> --repair
```

Las reglas son deliberadamente tímidas:

- se comprueba la **existencia** del proceso, nunca se le manda una señal;
- un proceso que sigue vivo se deja **completamente en paz**: puede ser un agente
  sano, o puede ser un programa ajeno que heredó ese identificador tras un
  reinicio;
- solo se cierra el que provablemente ya no existe, y solo como `INTERRUPTED`:
  nunca como fallido, y nunca como correcto.

```text
  PROCESS_GONE EXEC-4T7BQ1ZC (ASG-9MW2HK5D): process 24188 no longer exists
  Closed 1 abandoned execution(s) as INTERRUPTED: EXEC-4T7BQ1ZC
  No process was signalled and no file was deleted.
```

Como el supervisor garantiza cerrar toda ejecución que abrió —incluso si el
Ctrl+C llega antes de lanzar el proceso—, esto es para crashes de verdad, no para
descuidos de FlowMarshal.
