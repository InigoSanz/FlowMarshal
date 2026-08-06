# ADR-0004 — Supervisor de procesos sobre asyncio

- **Estado**: aceptada
- **Fecha**: 2026-08-06
- **Fase**: 1

## Contexto

Toda la utilidad de FlowMarshal pasa por lanzar procesos externos: `git`, los
cuatro CLIs de agente, `docker`, y los comandos de verificación del proyecto
(`mvnw.cmd`, `npm.cmd`, ...).

Requisitos:

- ejecutar varios procesos a la vez (fase 5);
- capturar stdout y stderr por separado;
- aplicar timeout a todo;
- cancelar sin dejar procesos huérfanos;
- funcionar en Windows con rutas que contienen espacios y con `.cmd`/`.bat`;
- no exponer nunca una superficie de inyección de comandos.

## Alternativas consideradas

**`subprocess.run` síncrono** — Simple, pero no permite ejecutar agentes en
paralelo ni transmitir logs en vivo. Habría que rehacerlo entero en la fase 5.

**`threading` + `subprocess`** — Funciona, pero coordinar cancelación y timeout
entre hilos es notablemente más frágil que con un bucle de eventos, y la
propagación de errores es peor.

**`shell=True`** — Descartado sin matices. Convierte cualquier ruta o argumento
con espacios, `&`, `|` o `%` en un problema de citado, y abre una vía de
inyección de comandos. Prohibido en todo el código.

**Envolver en `cmd.exe /c` para los `.cmd`** — Considerado seriamente para
`npm.cmd` y `mvnw.cmd`. Descartado: CPython ≥ 3.12.4 ya aplica las reglas de
citado de `cmd.exe` a los argumentos de los batch (corrección de
CVE-2024-1874), así que envolverlo a mano reintroduciría precisamente el
problema de citado que se quiere evitar. Es una de las razones de fijar Python
3.13 en el [ADR-0001](0001-python-cli.md).

## Decisión

Un contrato `ProcessRunner` con una única implementación real,
`AsyncioProcessRunner`, construida sobre `asyncio.create_subprocess_exec`.

**`AsyncioProcessRunner` es el único punto del código que lanza un proceso.**
Ningún comando Typer, ningún adaptador y ningún cliente Git llama a
`create_subprocess_exec`, `subprocess.Popen`, `subprocess.run` ni `os.system`.

### Reglas

1. **Los comandos son listas.** `ProcessRequest.command: list[str]`, validado
   con `min_length=1` y con `command[0]` no vacío. No existe ninguna ruta de
   código que acepte una cadena.

2. **Ruta absoluta como `argv[0]`.** `resolve_executable` usa `shutil.which`
   (que aplica `PATHEXT` en Windows) y el runner pasa la ruta resuelta. Así no
   hay duda de qué copia de una herramienta se ejecutó.

3. **Los fallos esperados son resultados, no excepciones.**

   | `ProcessOutcome` | Cuándo |
   | --- | --- |
   | `COMPLETED` | Terminó. Consulta `exit_code`. |
   | `TIMED_OUT` | Se agotó el plazo; se terminó el árbol. |
   | `NOT_FOUND` | `command[0]` no está en el `PATH`. |
   | `FAILED_TO_START` | Resuelto, pero el SO no pudo lanzarlo. |

4. **Timeout con `shield`.** El `communicate()` se protege con
   `asyncio.shield`, de modo que al vencer el plazo se mata el árbol y después
   se recoge la salida producida hasta ese momento. Sin `shield`, un timeout
   descartaría el diagnóstico más útil: lo último que el proceso llegó a
   imprimir.

5. **La cancelación termina el árbol y se propaga.** `asyncio.CancelledError`
   es la única excepción que atraviesa `run()`, y solo después de haber matado
   los procesos. Fingir que una cancelación es un resultado normal rompería la
   semántica de asyncio.

6. **Árbol completo, no solo el hijo.** `psutil` recorre los descendientes,
   hace `terminate`, espera un margen y escala a `kill`. `npm.cmd` lanza
   `node`, `mvnw.cmd` lanza una JVM, y un agente lanza lo que quiera.

7. **Decodificación tolerante.** Se intenta UTF-8, luego la codificación
   preferida del sistema, y como último recurso UTF-8 con reemplazo. Una
   consola española produce cp850/cp1252 mientras los CLIs modernos emiten
   UTF-8, a veces en la misma sesión. `decode_stream` nunca lanza excepciones.

8. **Nunca se registran valores de variables de entorno**, solo sus nombres.

## Consecuencias

**Positivas**

- Un solo lugar donde aplicar timeout, cancelación, registro y auditoría.
- La ejecución paralela de la fase 5 no requiere rediseño: es `asyncio.gather`
  sobre el mismo runner.
- `FakeProcessRunner` permite probar todo lo que hay por encima sin lanzar nada.
- La inyección de comandos no es posible por construcción, no por disciplina.

**Negativas**

- El código de dominio es asíncrono, y los comandos Typer son síncronos: cada
  uno abre su propio `asyncio.run()`. Es un coste pequeño y explícito.
- `psutil` es una dependencia adicional. Justificada: la terminación de árboles
  en Windows no es razonable de escribir a mano.
- El bucle de eventos de Windows debe soportar subprocesos. Lo hace: el
  Proactor es el predeterminado desde Python 3.8.

**Neutras**

- `ProcessRunner` declara solo `run()`. El `start()` con streaming en vivo se
  añadirá en la fase 5, cuando haya un consumidor real; declararlo ahora sería
  una abstracción sin uso.
