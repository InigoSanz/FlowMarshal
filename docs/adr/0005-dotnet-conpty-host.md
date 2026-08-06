# ADR-0005 — Host PTY en .NET sobre Windows ConPTY

- **Estado**: aceptada (implementación en la fase 6)
- **Fecha**: 2026-08-06
- **Fase**: decidida en la 1, implementada en la 6

Contrato detallado: [`../pty-host.md`](../pty-host.md).

## Contexto

Las interfaces interactivas de `claude`, `codex`, `agent` y `agy` son
aplicaciones de terminal completas: redibujan la pantalla, leen teclas sueltas,
reaccionan al redimensionado y emiten secuencias ANSI.

Con `asyncio.subprocess.PIPE` no hay TTY, y un CLI de este tipo puede degradar
a modo no interactivo, desactivar el color, bloquearse esperando una entrada con
otro formato, o perder por completo la gestión del tamaño de ventana.

Windows resuelve esto con **ConPTY** (`CreatePseudoConsole`, Windows 10 1809+).
La biblioteca estándar de Python no lo expone.

## Alternativas consideradas

**`pywinpty` / `winpty`** — Bindings de Python para pseudoconsolas de Windows.
Descartada: añade una dependencia binaria al núcleo, su mantenimiento ha sido
irregular, y ata la instalación de FlowMarshal a la disponibilidad de ruedas
compiladas para cada versión de Python.

**`ctypes` sobre la API Win32 desde Python** — Sin dependencias nuevas. Descartada:
`CreatePseudoConsole` requiere manejar `STARTUPINFOEX`, listas de atributos,
handles y bombeo de pipes. Escrito con `ctypes` es un cuerpo de código difícil
de leer, difícil de probar y con fugas de handles fáciles de introducir. Es el
tipo de código que no se quiere depurar a las dos de la mañana.

**Solo modo heredado** (el proceso hereda la terminal de FlowMarshal) — Simple y
sin dependencias, y **se implementará igualmente** como nivel intermedio. Pero
no permite multiplexar varias sesiones ni capturar la salida para checkpoints,
que es lo que hace útil a FlowMarshal.

**Emulador de terminal en Python (pyte, Textual)** — Resuelve la presentación,
no el problema: sigue sin haber pseudoconsola y el CLI sigue sin ver un TTY.

## Decisión

Un ejecutable auxiliar independiente, **`FlowMarshal.PtyHost.exe`**, escrito en
.NET, en `src-dotnet/FlowMarshal.PtyHost/`.

.NET porque tiene acceso directo y mantenible a la API Win32, es el entorno
donde ConPTY está mejor documentado, y el usuario ya trabaja con .NET.

### Alcance estricto

El host **solo** hace de adaptador de terminal:

- crea y gestiona la sesión ConPTY;
- lanza un comando dentro de ella;
- transmite entrada y salida;
- gestiona el resize;
- propaga cancelación y termina el árbol de procesos.

No contiene lógica de tareas, ni de Git, ni de planificación, ni de relevo. No
maneja credenciales ni persistencia. Toda la inteligencia se queda en Python.

### Transporte: named pipe local

`\\.\pipe\flowmarshal-pty-<session-id>`, con ACL restringida al usuario actual.

| Alternativa | Descartada porque |
| --- | --- |
| stdin/stdout heredados | Mezcla datos de terminal y control en el mismo canal, y `attach`/`detach` obligaría a reciclar el proceso host. |
| TCP en `127.0.0.1` | Abre un puerto accesible a cualquier proceso del equipo, sin ninguna ventaja compensatoria. |

Los named pipes son nativos en Windows y en .NET, no abren puertos, y su ACL es
restringible. La comunicación nunca sale del equipo local.

### Protocolo

Mensajes con prefijo de longitud: 1 byte de tipo, 4 bytes de longitud LE,
carga. Dos clases separadas: **datos de terminal** (bytes opacos, sin
interpretar) y **control** (JSON UTF-8). La versión se negocia en
`hello`/`ready`; una versión no soportada produce un error explícito y cierre,
nunca un comportamiento aproximado.

Los comandos viajan como listas de argumentos, igual que en el núcleo Python.

### Independencia del build

El proyecto .NET **no entra en el build de Python**, ni ahora ni en la fase 6.
`uv sync`, `uv run pytest`, `uv run ruff check .` y `uv run mypy src` no
requieren el SDK de .NET. El host es un binario auxiliar opcional cuya ruta se
configura en `pty.host_path`.

### Degradación

FlowMarshal intenta, en orden: modo gestionado (no interactivo, salida
estructurada) → modo heredado (hereda la terminal) → host PTY. Solo se recurre
al host cuando hacen falta interactividad y captura a la vez.

## Consecuencias

**Positivas**

- El núcleo Python se mantiene libre de detalles nativos de Windows.
- El host se puede reemplazar, reescribir o eliminar sin tocar la lógica.
- Se puede probar con un programa de consola falso, sin agentes reales.
- Sin puertos abiertos y sin secretos en el canal.

**Negativas**

- Dos ecosistemas en el repositorio a partir de la fase 6.
- El SDK de .NET pasa a ser requisito de *desarrollo* del host (no de FlowMarshal).
- Es el componente de mayor riesgo técnico del producto: ConPTY, gestión de
  handles y terminación de árboles son territorio de errores sutiles.
- Un salto de proceso adicional añade latencia al flujo de terminal. Debería
  ser imperceptible frente al tiempo de respuesta de un agente.

**Neutras**

- `flowmarshal doctor` ya informa `PTY Host: NOT INSTALLED` sin exigir que el
  componente exista, de modo que la transición a la fase 6 no cambia el
  comportamiento de nada.
- `AgentCapabilities.pty_required` señala qué agentes lo necesitan. Los valores
  declarados hoy son suposiciones razonables; se confirmarán contra los CLI
  reales en la fase 5.
