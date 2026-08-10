# Capacidades de los agentes

Qué sabe hacer cada CLI **en esta máquina**, cómo lo averigua FlowMarshal y por
qué no se lo cree de la configuración.

Decisión de fondo: [ADR-0013](adr/0013-runtime-agent-capability-probing.md).
Política de seguridad: [`provider-safety.md`](provider-safety.md).

---

## 1. La sonda

```powershell
flowmarshal agent probe                 # matriz de todos los agentes
flowmarshal agent probe claude -c       # solo uno
flowmarshal agent probe claude --evidence
```

Ejecuta exactamente dos cosas por agente:

```text
<ejecutable> --version
<ejecutable> --help
```

**No envía ningún prompt, no consume cuota y no lee credenciales.** Se puede
lanzar tantas veces como se quiera.

Un ejemplo de salida, tomado de una máquina concreta:

```text
 Agent         Installed  Version              Headless safety       Structured    Resume  Planning  Model
 ───────────────────────────────────────────────────────────────────────────────────────────────────────
 claude        yes        2.1.224 (Claude…)    SAFE_HEADLESS         json_stream   yes     yes       yes
 codex         yes        codex-cli 0.146.1    SAFE_HEADLESS         json_stream   yes     yes       yes
 cursor        no         -                    UNAVAILABLE           ?             no      no        no
 antigravity   no         -                    UNAVAILABLE           ?             no      no        no
```

**Es un ejemplo, no una tabla de referencia.** Depende de qué esté instalado y de
qué versión: los mismos cuatro agentes dan otra matriz en otro equipo, o en el
mismo tras una actualización. Lo que vale es la que salga en el tuyo.

---

## 2. Niveles de seguridad headless

| Nivel | Significa | ¿Puede implementar? |
| --- | --- | --- |
| `SAFE_HEADLESS` | Tiene un modo de escritura **acotado al workspace** | Sí |
| `READ_ONLY_HEADLESS` | Responde sin terminal, pero no puede modificar | No. Puede planificar **si** la sonda observó también esa capacidad |
| `INTERACTIVE_REQUIRED` | Instalado, pero automatizarlo con seguridad exige terminal | No, hasta la fase 6 |
| `UNAVAILABLE` | No instalado, deshabilitado o inservible en esta máquina | No, y tampoco planifica ni revisa |

El nivel acota lo que se puede hacer; no lo concede. `READ_ONLY_HEADLESS` no
implica planificar: eso lo decide la capacidad `planning`, que también sale de la
sonda. Y un `UNAVAILABLE` **no puede nada** en esa máquina —ni ejecutar, ni
planificar, ni revisar— porque no hay binario al que llamar.

Solo se concede `SAFE_HEADLESS` cuando la ayuda documenta un modo acotado
concreto —`--permission-mode acceptEdits`, `--sandbox workspace-write`—. Un CLI
cuya única forma de escribir es apagar sus confirmaciones **no** lo obtiene, por
mucho que esté instalado: ver
[ADR-0016](adr/0016-safe-headless-provider-policy.md).

---

## 3. Las demás capacidades

| Capacidad | Qué decide | Cómo se detecta |
| --- | --- | --- |
| `structured_output` | Si la salida se parsea o solo se lee | `--output-format`, `--json` y sus valores |
| `session_resume` | Si una continuación reanuda la sesión nativa | `--resume`, subcomando `resume` |
| `planning` | Si el agente puede ser coordinador de un plan | Existe un modo de solo lectura no interactivo |
| `model_selection` | Si `--model` se puede pasar | La ayuda documenta un flag de modelo |

Cada una vale `SUPPORTED`, `UNSUPPORTED` o `UNKNOWN`. **`UNKNOWN` nunca se trata
como soportada**: FlowMarshal no construye una invocación alrededor de un flag
que no ha visto.

---

## 4. Configuración contra realidad

La configuración declara **intención**:

```yaml
agents:
  claude:
    executable: claude
    enabled: true
    model: null
    capabilities:
      structured_output: true   # una declaración, no un hecho
```

La sonda observa el **binario instalado**. Cuando discrepan, gana la sonda, y la
matriz lo dice:

```text
  claude: configuration declares structured output, but the installed CLI does
          not document it; the probe wins
```

El motivo es práctico: pasarle `--output-format` a un CLI que no lo tiene
convierte una ejecución en un error de argumentos, y el usuario acaba
depurando FlowMarshal en vez de leyendo un mensaje claro.

---

## 5. Qué se guarda, y qué no

Se guarda, acotado: ejecutable, ruta resuelta, versión, nivel de seguridad, cada
capacidad con su evidencia (un fragmento del texto de ayuda), la marca de tiempo
del sondeo y las notas.

**No se guarda nunca**: tokens, cookies, credenciales, variables de entorno,
ficheros privados del proveedor ni nada fuera del ejecutable resuelto.

---

## 6. Qué busca FlowMarshal en cada proveedor

Lo que sigue es **qué se busca**, no qué tiene tu máquina. Lo segundo lo dice
`flowmarshal agent probe`, y es lo único que FlowMarshal usa.

**Claude Code** — busca `-p/--print` para el modo no interactivo,
`--permission-mode acceptEdits` para la escritura acotada, los valores de
`--output-format`, `--resume` y `--permission-mode plan` para planificar.

**Codex CLI** — busca el subcomando `exec`, los valores de `--sandbox`
(`workspace-write` para escribir, `read-only` para planificar), `--json` y
`codex exec resume`.

**Cursor Agent** — la detección es por marcadores declarados en
`CURSOR_MARKERS`, porque el ejecutable ni siquiera tiene un nombre fijo (`agent`
o `cursor-agent`, configurable). No hay hoy en la lista ningún flag de escritura
**acotada**: los conocidos (`--force` y similares) escriben aprobándolo todo, y
FlowMarshal no los usa. Si una build documenta un modo acotado, añadir su flag a
`CURSOR_MARKERS.bounded_write` es el cambio completo.

**Antigravity** — igual, con `ANTIGRAVITY_MARKERS`. No se ha podido contrastar
contra el binario real, así que la lista de marcadores es una hipótesis y se dice
así en su módulo.

> **Ninguna de estas descripciones afirma lo que un proveedor puede hacer en tu
> equipo.** Un CLI que no está instalado sale `UNAVAILABLE` y no ejecuta, ni
> planifica, ni revisa. Uno instalado ofrece lo que su versión documente, y eso
> cambia entre versiones. La respuesta siempre es la misma:
>
> ```powershell
> flowmarshal agent probe
> ```
