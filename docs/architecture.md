# Arquitectura

Este documento describe **lo que existe hoy** (fase 1). Para el producto
completo, consulta [`../PROJECT_GUIDE.md`](../PROJECT_GUIDE.md); para lo que
falta, [`backlog.md`](backlog.md).

---

## 1. Principio rector

FlowMarshal se organiza en tres capas con una dirección de dependencia estricta:

```text
┌───────────────────────────────────────────────────────────┐
│  Presentación        flowmarshal.cli · flowmarshal.ui           │
│  Typer + Rich. Interpreta comandos y dibuja tablas.       │
│  NUNCA lanza procesos.                                    │
└───────────────────────────┬───────────────────────────────┘
                            │ depende de
┌───────────────────────────▼───────────────────────────────┐
│  Infraestructura     flowmarshal.processes · .git            │
│                      flowmarshal.config · .agents            │
│                      flowmarshal.diagnostics                 │
│  Implementa los contratos del dominio. Toca el SO.        │
└───────────────────────────┬───────────────────────────────┘
                            │ depende de
┌───────────────────────────▼───────────────────────────────┐
│  Dominio             flowmarshal.domain · flowmarshal.errors    │
│  Modelos y contratos. Sin E/S, sin dependencias hacia     │
│  arriba, sin conocimiento de Typer, Rich ni subprocess.   │
└───────────────────────────────────────────────────────────┘
```

`flowmarshal.domain` no importa nada de las otras dos capas. Esta regla es lo que
permite sustituir cualquier pieza por un doble en las pruebas.

---

## 2. Contratos

Cinco abstracciones. Cada una tiene al menos una implementación real y una
falsa o instrumentable.

| Contrato | Definido en | Implementaciones |
| --- | --- | --- |
| `ProcessRunner` | `domain/process.py` | `AsyncioProcessRunner`, `FakeProcessRunner` |
| `AgentAdapter` | `domain/agents.py` | `Claude`/`Codex`/`Cursor`/`Antigravity`, `FakeAgentAdapter` |
| `ConfigurationLoader` | `config/loader.py` | `YamlConfigurationLoader` |
| `GitClient` | `domain/git.py` | `GitCliClient` |
| `DiagnosticCheck` | `domain/diagnostics.py` | 11 comprobaciones en `diagnostics/checks.py` |

Se implementan como clases base abstractas, no como `typing.Protocol`. El
motivo es práctico: las clases base permiten heredar comportamiento común
(`ExternalCliAgentAdapter`, `BaseCheck`) y mantienen `isinstance` utilizable.

### 2.1 `ProcessRunner`

```python
class ProcessRunner:
    async def run(self, request: ProcessRequest) -> ProcessResult: ...
```

Reglas que respeta toda implementación:

- **Los comandos son listas.** `ProcessRequest.command: list[str]`, validado con
  `min_length=1`. No existe ninguna ruta de código que acepte una cadena.
- **No lanza excepciones por fallos esperados.** Un ejecutable ausente, un
  código de salida distinto de cero o un timeout se comunican mediante
  `ProcessOutcome`, no mediante `raise`.
- **`asyncio.CancelledError` sí se propaga**, pero solo después de haber
  terminado el árbol de procesos.
- **Nunca se registran valores de variables de entorno**, solo sus nombres.

`ProcessOutcome`:

| Valor | Significado |
| --- | --- |
| `COMPLETED` | El proceso terminó. Consulta `exit_code`. |
| `TIMED_OUT` | Se agotó el plazo y se mató el árbol. |
| `NOT_FOUND` | `command[0]` no se pudo resolver en el `PATH`. |
| `FAILED_TO_START` | Se resolvió, pero el SO no pudo lanzarlo. |

### 2.2 `AgentAdapter`

En fase 1 solo declara metadatos y `probe()`. `start()`, `create_checkpoint()`
y `cancel()` **no están declarados**: un método sin implementación real sería
peor que su ausencia. Llegan en las fases 2 y 5.

`ExternalCliAgentAdapter` concentra toda la lógica de sondeo; las cuatro
subclases reales solo aportan identidad y capacidades declaradas.

### 2.3 `ConfigurationLoader`

Tres capas, de menor a mayor precedencia:

1. valores por defecto integrados (`default_agent_settings()`);
2. `%USERPROFILE%\.flowmarshal\config.yaml`;
3. `<repositorio>\.flowmarshal\project.yaml`.

La fusión es profunda y clave a clave. Los valores por defecto actúan como
**capa base real**, no como respaldo del modelo Pydantic: por eso un
`project.yaml` que solo redefine `agents.codex.model` no elimina a los otros
cuatro agentes. Para retirar un agente se usa `enabled: false`.

La validación ocurre **una sola vez, después de fusionar**, de modo que una capa
de proyecto no puede introducir una combinación inválida.

### 2.4 `GitClient`

Solo lectura en fase 1: `version()`, `repository_root()`, `describe()`. Se
apoya en `ProcessRunner`, así que no lanza procesos por su cuenta y es
completamente testeable con `FakeProcessRunner`.

Ramas, worktrees, commits e integración llegan en fase 3.

### 2.5 `DiagnosticCheck`

Una comprobación, una pregunta, un `CheckResult`. Nunca lanza excepciones por
una herramienta ausente. Si aun así lanza, `run_checks` la convierte en una fila
`ERROR` con el contexto registrado, sin abortar el resto.

Solo `ERROR` hace que `flowmarshal doctor` salga con código distinto de cero. Que
falte una herramienta es información, no un fallo: informar de ello es
precisamente para lo que existe el comando.

---

## 3. Estructura del paquete

```text
src/flowmarshal/
├── __init__.py            get_version()
├── __main__.py            python -m flowmarshal
├── errors.py              FlowMarshalError y descendientes
├── domain/
│   ├── process.py         ProcessRequest, ProcessResult, ProcessRunner
│   ├── agents.py          AgentId, AgentCapabilities, AgentAdapter
│   ├── git.py             GitRepositoryInfo, GitClient
│   ├── diagnostics.py     CheckStatus, CheckResult, DiagnosticCheck
│   └── verification.py    VerificationSuite (usado por init, ejecutado en fase 7)
├── processes/
│   ├── executables.py     resolucion con PATHEXT
│   ├── encoding.py        decodificacion tolerante de la consola
│   ├── tree.py            terminacion del arbol de procesos (psutil)
│   ├── asyncio_runner.py  UNICO punto donde se lanza un proceso
│   └── fake.py            FakeProcessRunner
├── git/cli_client.py      GitCliClient
├── config/
│   ├── settings.py        RuntimeSettings (pydantic-settings, FLOWMARSHAL_*)
│   ├── paths.py           rutas conocidas
│   ├── models.py          FlowMarshalConfig y submodelos
│   ├── merge.py           deep_merge
│   ├── loader.py          YamlConfigurationLoader
│   └── scaffold.py        generacion de .flowmarshal/
├── agents/
│   ├── base.py            ExternalCliAgentAdapter
│   ├── claude.py codex.py cursor.py antigravity.py fake.py
│   └── registry.py        AgentRegistry, build_registry
├── diagnostics/
│   ├── context.py         DiagnosticContext (memoiza el estado del repo)
│   ├── checks.py          las 11 comprobaciones
│   └── runner.py          build_default_checks, run_checks
├── cli/
│   ├── app.py             aplicacion Typer
│   ├── context.py         composition root + handled_errors
│   ├── logging_setup.py
│   └── commands/          doctor.py init.py config.py agent.py
└── ui/
    ├── console.py
    └── tables.py
```

---

## 4. Flujo de un comando

`flowmarshal doctor` como ejemplo representativo:

```text
1. Typer invoca cli/commands/doctor.py
2. build_context(): busca .flowmarshal hacia arriba, carga y valida la
   configuracion, construye AsyncioProcessRunner, GitCliClient y AgentRegistry
3. Se construye un DiagnosticContext (memoiza el estado del repositorio)
4. build_default_checks() arma la lista, con las filas de agente tomadas
   del registro y no de una lista fija
5. run_checks() las ejecuta con asyncio.gather, preservando el orden
6. ui/tables.py dibuja la tabla Rich
7. Codigo de salida: 1 solo si alguna comprobacion fallo internamente
```

El *composition root* está en `cli/context.py`. Ningún módulo de comando
construye un runner, un cliente Git o un adaptador: los recibe ya cableados.

### Por qué se memoiza el estado del repositorio

Cuatro comprobaciones (`Repository`, `Git Branch`, `Remote origin`,
`Pending changes`) necesitan el mismo dato. Sin memoización serían 20
invocaciones de `git` en lugar de 5. `DiagnosticContext.repository()` protege la
caché con un `asyncio.Lock`, porque las comprobaciones se ejecutan en paralelo.

---

## 5. Windows

Decisiones tomadas específicamente por la plataforma objetivo:

| Problema | Solución |
| --- | --- |
| Rutas con espacios | Nunca se construyen líneas de comando; los argumentos viajan como lista y el SO no los vuelve a dividir. |
| `.exe`, `.cmd`, `.bat` | `shutil.which` aplica `PATHEXT`. Se pasa siempre la **ruta absoluta** resuelta, para que no haya duda de qué copia se ejecutó. |
| `npm.cmd`, `mvnw.cmd` | CPython ≥ 3.12.4 aplica las reglas de citado de `cmd.exe` a los argumentos de los batch (corrección de CVE-2024-1874). FlowMarshal exige Python 3.13, así que no necesita `shell=True` ni envolver en `cmd.exe /c`. |
| Codificación de consola | `decode_stream` intenta UTF-8 y después la codificación preferida del sistema, con reemplazo como último recurso. Una consola española produce cp850/cp1252 mientras los CLI modernos emiten UTF-8. |
| Árboles de procesos | `psutil` recorre los descendientes, hace `terminate`, espera y escala a `kill`. |
| `%USERPROFILE%`, `%LOCALAPPDATA%` | `expand_path` acepta `%VAR%`, `${VAR}` y `~`. |
| Nombres de usuario con acentos | La ruta `C:\Users\Iñigo` atraviesa todo el sistema; por eso los archivos se leen y escriben con `encoding` explícito. |

No se usa Bash. No hay ningún script `.sh`. Los lanzadores son
`scripts/flowmarshal.cmd` y `scripts/flowmarshal.ps1`.

`shell=True` no aparece en ningún punto del código. `os.system` tampoco.

---

## 6. Configuración

Dos nociones distintas de "global", deliberadamente separadas:

| Concepto | Ruta | Motivo |
| --- | --- | --- |
| Configuración de usuario | `%USERPROFILE%\.flowmarshal\config.yaml` | El usuario la edita a mano y espera encontrarla junto a sus otros dotfiles. |
| Estado y datos locales | `%LOCALAPPDATA%\FlowMarshal` (vía `platformdirs`) | Worktrees, logs y caché son datos de máquina, no ajustes. |

Overrides por entorno, mediante `pydantic-settings`:

| Variable | Efecto |
| --- | --- |
| `FLOWMARSHAL_HOME` | Sustituye el directorio de configuración global. |
| `FLOWMARSHAL_CONFIG_FILE` | Sustituye la ruta completa del `config.yaml`. |

`FLOWMARSHAL_HOME` es también lo que mantiene la suite de pruebas fuera del
`%USERPROFILE%` real del desarrollador.

---

## 7. Estrategia de pruebas

| Nivel | Qué usa | Qué comprueba |
| --- | --- | --- |
| Unitario | `FakeProcessRunner`, resolutor inyectado | Lógica: adaptadores, Git, configuración, diagnóstico |
| Proceso | Intérprete de Python real | Timeout, cancelación, códigos de salida, `.cmd`, codificación |
| Integración Git | Repositorios temporales reales | Rama, HEAD desprendido, remote, cambios pendientes |
| CLI | `typer.testing.CliRunner` | Códigos de salida y salida por consola |

Invariantes de la suite:

- **Ninguna prueba invoca `claude`, `codex`, `agent` ni `agy`.** Los adaptadores
  reciben un resolutor de ejecutables inyectado, de modo que el resultado no
  depende de lo que el desarrollador tenga instalado.
- **Ninguna prueba lee el `%USERPROFILE%` real**, gracias a un fixture `autouse`
  que redirige `FLOWMARSHAL_HOME`.
- Las pruebas de CLI vacían el `PATH`, lo que además ejercita el caso "no hay
  nada instalado" que `doctor` existe para manejar.
- Las pruebas de Git real se omiten automáticamente si `git` no está presente.

---

## 8. Lo que aún no existe

Ninguna de estas piezas está esbozada en el código. Se añadirán cuando les
toque, no como huecos vacíos:

- Orquestador, planificador, gestor de tareas y checkpoints.
- Gestor de worktrees.
- Motor de verificación (el **modelo** `VerificationSuite` sí existe, porque
  `init` genera el archivo y las pruebas lo validan).
- Gestor de integración.
- Host PTY .NET → [`pty-host.md`](pty-host.md).
- Persistencia en `%LOCALAPPDATA%\FlowMarshal`.

---

## 9. ADRs

| ADR | Decisión |
| --- | --- |
| [0001](adr/0001-python-cli.md) | Python 3.13 + uv + Typer como núcleo |
| [0002](adr/0002-use-native-git.md) | Git CLI nativa en lugar de GitPython |
| [0003](adr/0003-worktree-isolation.md) | Aislamiento mediante Git worktrees |
| [0004](adr/0004-asyncio-process-supervisor.md) | Supervisor de procesos sobre asyncio |
| [0005](adr/0005-dotnet-conpty-host.md) | Host PTY en .NET sobre ConPTY |
