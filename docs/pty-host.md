# FlowMarshal.PtyHost — contrato

> **Estado: diseño. No implementado.** Llega en la fase 6.
> En fase 1 solo existe este documento, el [ADR-0005](adr/0005-dotnet-conpty-host.md)
> y la comprobación `PTY Host` de `flowmarshal doctor`, que informa del estado sin
> exigir que el componente exista.

---

## 1. Problema

Las interfaces interactivas de `claude`, `codex`, `agent` y `agy` son
aplicaciones de terminal completas: redibujan la pantalla, leen teclas sueltas,
reaccionan al redimensionado y usan secuencias ANSI.

Redirigir sus flujos con `asyncio.subprocess.PIPE` no basta. Sin una consola
real, un CLI de este tipo puede:

- detectar que no hay TTY y degradar a un modo no interactivo;
- desactivar el color y el redibujado;
- bloquearse esperando entrada que nunca llega con el formato esperado;
- perder por completo la gestión del tamaño de ventana.

Windows ofrece **ConPTY** (`CreatePseudoConsole`, Windows 10 1809 o superior)
como solución nativa. Python no expone ConPTY en su biblioteca estándar. .NET
sí puede invocarlo de forma directa y mantenible.

---

## 2. Decisión

Un ejecutable auxiliar independiente:

```text
src-dotnet/FlowMarshal.PtyHost/  →  FlowMarshal.PtyHost.exe
```

El núcleo Python conserva toda la lógica de negocio y trata al host como un
detalle de infraestructura sustituible.

### Fuera de alcance del host

El host **no** contiene, ni contendrá:

- lógica de tareas, planificación, relevo o integración;
- conocimiento de Git;
- conocimiento de qué agente está ejecutando;
- credenciales, tokens o cualquier secreto;
- persistencia.

Es un adaptador de terminal. Nada más. Si una función se puede hacer en Python,
se hace en Python.

---

## 3. Responsabilidades

1. Crear y gestionar una sesión ConPTY.
2. Lanzar un comando dentro de esa pseudoconsola, con directorio de trabajo y
   variables de entorno permitidas.
3. Transmitir la entrada del usuario hacia el proceso hijo.
4. Emitir la salida de la pseudoconsola hacia FlowMarshal.
5. Gestionar el redimensionado de la terminal.
6. Propagar cancelación.
7. Terminar el árbol de procesos al cerrar.
8. Notificar la salida del proceso y su código.

---

## 4. Transporte: named pipe local

**Decisión**: un named pipe de Windows por sesión.

```text
\\.\pipe\flowmarshal-pty-<session-id>
```

`<session-id>` es un GUID generado por FlowMarshal y pasado al host por línea de
comandos.

**Por qué named pipe y no las alternativas:**

| Opción | Descartada porque |
| --- | --- |
| stdin/stdout heredados | Mezcla datos de terminal y mensajes de control en el mismo canal, y `attach`/`detach` obligaría a reciclar el proceso host. |
| TCP en `127.0.0.1` | Abre un puerto local accesible a cualquier proceso del equipo. Peor perfil de seguridad sin ninguna ventaja. |

Los named pipes son nativos en Windows y en .NET
(`NamedPipeServerStream`), no abren puertos, y su ACL puede restringirse al
usuario actual. La comunicación **nunca** sale del equipo local.

---

## 5. Protocolo

### 5.1 Framing

Mensajes con prefijo de longitud sobre el pipe:

```text
┌────────────┬────────────┬─────────────────────┐
│ tipo       │ longitud   │ carga               │
│ 1 byte     │ 4 bytes LE │ `longitud` bytes    │
└────────────┴────────────┴─────────────────────┘
```

Dos clases de mensaje, deliberadamente separadas:

| Clase | Tipos | Carga |
| --- | --- | --- |
| **Datos de terminal** | `0x01` stdin, `0x02` stdout | Bytes en crudo, sin interpretar |
| **Control** | `0x10`–`0x1F` | JSON UTF-8 |

Los datos de terminal viajan como bytes opacos: FlowMarshal no interpreta
secuencias ANSI, solo las reenvía.

### 5.2 Mensajes de control

FlowMarshal → host:

| Tipo | Nombre | Carga |
| --- | --- | --- |
| `0x10` | `hello` | `{"protocol": 1}` |
| `0x11` | `start` | `{"command": ["claude"], "cwd": "...", "env": {...}, "cols": 120, "rows": 30}` |
| `0x12` | `resize` | `{"cols": 140, "rows": 40}` |
| `0x13` | `cancel` | `{"grace_ms": 3000}` |

Host → FlowMarshal:

| Tipo | Nombre | Carga |
| --- | --- | --- |
| `0x18` | `ready` | `{"protocol": 1, "host_version": "..."}` |
| `0x19` | `started` | `{"pid": 1234}` |
| `0x1A` | `exited` | `{"exit_code": 0}` |
| `0x1B` | `error` | `{"code": "START_FAILED", "message": "..."}` |

`command` es una **lista de argumentos**, igual que en el núcleo Python. El host
no acepta líneas de comando como cadena.

### 5.3 Versionado

`hello` y `ready` negocian `protocol`. Si el host no soporta la versión que
FlowMarshal pide, responde `error` con `code: "UNSUPPORTED_PROTOCOL"` y cierra. Un
host desactualizado debe fallar de forma explícita, nunca comportarse de forma
aproximada.

---

## 6. Seguridad

- El pipe se crea con una ACL restringida al usuario actual.
- No se abre ningún puerto de red.
- El host recibe **solo** las variables de entorno que FlowMarshal le pasa
  explícitamente; no reenvía el entorno completo.
- Ni el host ni FlowMarshal registran el contenido del flujo de terminal: puede
  contener código fuente, rutas internas o datos que el agente esté mostrando.
- El host termina el árbol de procesos completo al cerrar la sesión.

---

## 7. Pruebas

El host debe poder probarse **sin ningún agente real**:

- un programa de consola falso incluido en el repositorio (escribe, lee una
  tecla, reacciona a resize, sale con un código dado);
- pruebas del framing y del versionado sin ConPTY;
- pruebas del ciclo completo con el programa falso;
- pruebas de cancelación que comprueban que no quedan procesos vivos.

---

## 8. Distribución

- Proyecto .NET independiente en `src-dotnet/FlowMarshal.PtyHost/`.
- **No entra en el build de Python.** `uv sync` y `uv run pytest` no requieren
  el SDK de .NET, ni ahora ni en la fase 6.
- Se distribuye como binario auxiliar de Windows.
- Su ruta se configura en `pty.host_path`. Cuando es `null`, `flowmarshal doctor`
  informa `NOT INSTALLED` y FlowMarshal recurre al modo heredado.

---

## 9. Estrategia de degradación

FlowMarshal intenta, en este orden:

1. **Modo gestionado**: proceso no interactivo con salida estructurada. Es el
   preferido siempre que el CLI lo permita.
2. **Modo heredado**: el proceso hereda la terminal de FlowMarshal. Simple, sin
   dependencias, pero no permite multiplexar ni capturar la sesión.
3. **Host PTY**: solo cuando hacen falta interactividad y captura a la vez.

`AgentCapabilities.pty_required` indica qué agentes necesitan el nivel 3. Los
valores declarados hoy en los adaptadores son suposiciones razonables y se
confirmarán contra los CLI reales en la fase 5.
