# ADR-0001 — Python 3.13 con uv y Typer como núcleo

- **Estado**: aceptada
- **Fecha**: 2026-08-06
- **Fase**: 1

## Contexto

FlowMarshal debe coordinar CLIs de agentes en Windows. Requisitos del núcleo:

- lanzar procesos externos con timeout, cancelación y captura de flujos;
- concurrencia para ejecutar varios agentes a la vez (fase 5);
- ejecutar `git` y analizar su salida;
- una interfaz de terminal legible en PowerShell y CMD;
- configuración validada;
- que un desarrollador pueda ponerlo en marcha sin ceremonia.

El usuario trabaja habitualmente con Java/Spring Boot, .NET, Angular y Oracle,
así que el lenguaje del núcleo no viene impuesto por el ecosistema del trabajo.

## Alternativas consideradas

**.NET/C#** — Encaja de forma natural con ConPTY y con el entorno Windows del
usuario. Descartada como núcleo porque la iteración es más lenta para una
herramienta de línea de comandos, y porque el único punto donde .NET es
realmente superior (la pseudoconsola) se puede aislar en un componente
auxiliar. Ver [ADR-0005](0005-dotnet-conpty-host.md).

**Spring Boot** — Excluido explícitamente por el usuario. Sería un servidor
para una herramienta que debe ser un ejecutable local.

**Node.js/TypeScript** — Buen soporte de procesos y muchos CLIs de agente están
escritos en él. Descartado por preferencia de mantenimiento y porque el tipado
estricto de Mypy sobre modelos Pydantic da mejores garantías para la validación
de configuración y planes.

**Go** — Distribución en un binario, excelente concurrencia. Descartado por
menor velocidad de iteración en el modelado de datos y validación, que es
mucho del trabajo de las fases 4 y 7.

## Decisión

**Python 3.13**, gestionado con **uv**, estructura `src/`, CLI con **Typer**,
presentación con **Rich**, modelos con **Pydantic** y **Pydantic Settings**.

Elementos concretos y su motivo:

| Elección | Motivo |
| --- | --- |
| Python **3.13** exacto | CPython ≥ 3.12.4 cita correctamente los argumentos de los `.bat`/`.cmd` (corrección de CVE-2024-1874). Esto es lo que permite ejecutar `npm.cmd` y `mvnw.cmd` sin `shell=True`. Fijar 3.13 hace de esa garantía un requisito, no una casualidad. |
| **uv** | Instala también el intérprete: el usuario no necesita tener Python 3.13 preinstalado. Lockfile reproducible y sincronización rápida en Windows. |
| Estructura `src/` | Impide importar el paquete accidentalmente desde el directorio de trabajo, lo que haría que las pruebas midiesen algo distinto de lo instalado. |
| **Typer** | Subcomandos, validación y ayuda a partir de anotaciones de tipo, que ya son obligatorias por Mypy estricto. |
| **Rich** | Tablas legibles en la consola de Windows, con degradación limpia cuando no hay terminal. |
| **Pydantic** | La configuración y los planes de la fase 4 vienen de fuentes no fiables (archivos YAML, salida de agentes) y deben validarse antes de usarse. |
| **Mypy estricto** sobre `src` | El código coordina procesos externos; un `None` inesperado en esa capa es difícil de diagnosticar en tiempo de ejecución. |

Sin TUI completa (Textual) en el MVP: se evaluará más adelante solo si una
interfaz persistente aporta valor real.

## Consecuencias

**Positivas**

- Arranque en tres comandos: `git clone`, `uv sync`, `uv run flowmarshal doctor`.
- El tipado estricto detecta en el editor los errores propios de esta clase de
  herramienta.
- Pydantic da mensajes de error de configuración utilizables sin escribirlos.

**Negativas**

- Se necesita `uv` instalado. Mitigado: una línea de `winget`, documentada.
- La distribución final requerirá PyInstaller para producir `flowmarshal.exe`.
  Aplazado hasta que el producto esté estabilizado.
- El núcleo Python no puede usar ConPTY directamente. Es precisamente lo que
  motiva el ADR-0005.

**Neutras**

- Convivirán dos ecosistemas (Python y .NET) a partir de la fase 6. Se mantienen
  separados: el proyecto .NET no entra en el build de Python.
