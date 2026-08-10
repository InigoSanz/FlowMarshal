# FlowMarshal — Guía maestra del proyecto

> **Estado del proyecto: fases 1 a 5 completadas.**
>
> **Fase 1:** `--version`, `doctor`, `init`, `config show`, `agent list`,
> `agent probe`, las abstracciones `ProcessRunner`, `AgentAdapter`,
> `ConfigurationLoader`, `GitClient` y `DiagnosticCheck`, y los cinco
> adaptadores de agente.
>
> **Fase 2:** `task create/list/show/start/rebuild-state`, `status`, `logs`,
> `checkpoint create` y `handoff`. Historial append-only en `events.jsonl` como
> fuente canónica, `state.yaml` como proyección reconstruible, checkpoints con
> evidencia Git real y relevo manual entre agentes falsos.
>
> **Fase 3:** `task assign`, `workspace prepare`, `prepare-integration`, `list`,
> `show`, `remove` y `reconcile`. Cada línea de trabajo obtiene su propia rama y
> su propio Git worktree, creado desde el commit base registrado. El checkout
> del usuario no se modifica nunca; un relevo reutiliza el mismo worktree.
>
> **Fase 4:** `plan generate/import/list/show/validate/revise/regenerate/approve/
> reject/graph`, `task assignments` y `task complete-assignment`. Un plan es una
> propuesta: hasta que se aprueba una revisión concreta no existe ninguna
> asignación, ninguna rama y ningún proceso. Las revisiones son inmutables y su
> digest es verificable; aprobar emite un único evento con todas las
> asignaciones (ADR-0010, ADR-0011, ADR-0012).
>
> **Fase 5:** `run`, `execution list/show/reconcile`, `task accept-assignment`,
> `task continue-assignment` y `agent probe` con matriz de capacidades.
> FlowMarshal lanza de verdad los CLI instalados, en paralelo, cada uno en su
> worktree, y registra cada proceso como una ejecución propia (ADR-0013 a
> ADR-0016).
>
> **Importante:** lo que FlowMarshal puede pedirle a cada agente lo determina el
> sondeo de la CLI instalada, no una lista fija (ADR-0013). Un proveedor que no
> esté instalado sale `UNAVAILABLE` y en esa máquina no ejecuta, no planifica y
> no revisa; uno instalado ofrece lo que documente su versión. `flowmarshal
> agent probe` es la respuesta para cada equipo.
>
> **Importante:** FlowMarshal **no desactiva las protecciones de un proveedor**
> para poder automatizarlo. Solo lo conduce para escribir cuando su versión
> instalada ofrece un modo acotado al workspace; si la única alternativa es un
> flag de bypass, ese agente no implementa hasta la fase 6 (ADR-0016).
>
> **Importante:** un agente que termina limpio **no completa su asignación**. La
> deja `WAITING_FOR_USER` y una persona la acepta explícitamente. La verificación
> automática llega en la fase 7 (ADR-0014).
>
> No implementado: PTY interactivo, integración de ramas, motor de verificación
> y Docker Compose. Consulta [`docs/backlog.md`](docs/backlog.md).
>
> Este documento describe el producto **completo**, no solo lo ya construido.
> Para el diseño de lo implementado:
> [`docs/architecture.md`](docs/architecture.md),
> [`docs/task-lifecycle.md`](docs/task-lifecycle.md),
> [`docs/workspace-lifecycle.md`](docs/workspace-lifecycle.md),
> [`docs/worktree-safety.md`](docs/worktree-safety.md),
> [`docs/checkpoint-format.md`](docs/checkpoint-format.md),
> [`docs/planning-lifecycle.md`](docs/planning-lifecycle.md),
> [`docs/plan-schema.md`](docs/plan-schema.md),
> [`docs/path-ownership.md`](docs/path-ownership.md),
> [`docs/planning-context.md`](docs/planning-context.md),
> [`docs/managed-execution.md`](docs/managed-execution.md),
> [`docs/agent-capabilities.md`](docs/agent-capabilities.md),
> [`docs/execution-lifecycle.md`](docs/execution-lifecycle.md) y
> [`docs/provider-safety.md`](docs/provider-safety.md).

## 1. Resumen

**FlowMarshal** es un supervisor local de agentes de programación para Windows. Coordina las siguientes herramientas instaladas y autenticadas en el equipo del usuario:

- Claude Code, mediante `claude`.
- OpenAI Codex CLI, mediante `codex`.
- Cursor Agent CLI, mediante `agent`.
- Antigravity CLI, mediante `agy`.

FlowMarshal no sustituye a estos agentes y no utiliza directamente las API de sus proveedores. Ejecuta las CLIs locales existentes, usando las sesiones y suscripciones con las que el usuario ya está autenticado.

Su objetivo es permitir que una tarea de desarrollo pueda:

1. Analizarse y dividirse en subtareas.
2. Repartirse entre uno o varios agentes.
3. Ejecutarse en paralelo o secuencialmente.
4. Mantener cada cambio aislado mediante Git worktrees.
5. Transferirse de un agente a otro.
6. Integrarse de forma controlada.
7. Verificarse con comandos reales.
8. Prepararse para commit y push al servidor Git.

FlowMarshal debe reducir trabajo manual y pérdida de contexto. No debe convertirse en otro chat, otro editor o una plataforma que requiera infraestructura adicional.

---

## 2. Entorno objetivo

La primera versión se diseña para este entorno:

- Sistema operativo: Windows.
- Terminales: PowerShell y CMD.
- Usuario inicial: un único desarrollador.
- Lenguaje principal de FlowMarshal: Python.
- Gestor del proyecto Python: `uv`.
- Repositorios: Git instalado directamente en un servidor privado.
- Acceso al repositorio: mediante el remote Git configurado en cada proyecto.
- Proyectos habituales:
  - Python.
  - .NET y C#.
  - Visual Basic.
  - Java y Spring Boot.
  - Angular.
  - Oracle.
  - Docker y Docker Compose.
- Agentes instalados:
  - `claude`
  - `codex`
  - `agent`
  - `agy`
- Despliegue actual:
  - Prueba local mediante Docker Compose.
  - Conexión manual mediante PuTTY al servidor.
  - Descarga o actualización de ramas en el servidor.
  - Ejecución manual de Docker Compose.

El despliegue remoto no formará parte del primer MVP. Primero debe resolverse correctamente la coordinación de agentes, Git, aislamiento, relevo, integración y verificación.

---

## 3. Definición del producto

FlowMarshal debe resolver esta necesidad:

> Dada una tarea de desarrollo y un repositorio local, analizar si la tarea puede dividirse, proponer cómo repartirla entre Claude, Codex, Cursor y Antigravity, ejecutar el plan aprobado, controlar el estado de cada agente, integrar sus cambios y verificar el resultado.

La herramienta tendrá tres capacidades principales.

### 3.1 Orquestación

FlowMarshal propone una estrategia para resolver la tarea:

- Un único agente.
- Un agente implementador y otro revisor.
- Varios agentes en paralelo.
- Varios agentes secuenciales.
- Un coordinador, varios implementadores y un revisor.
- Participación de los cuatro agentes con roles diferentes.

La propuesta siempre debe mostrarse antes de comenzar.

### 3.2 Relevo

Una tarea o subtarea puede pasar de un agente a otro.

Ejemplo:

```text
Claude comienza una implementación
        ↓
Claude alcanza su límite de uso
        ↓
FlowMarshal captura el estado verificable
        ↓
Codex continúa en la misma rama y worktree
```

El relevo no intenta copiar la memoria interna del agente. Utiliza:

- La especificación original.
- El estado Git.
- El diff.
- Los archivos modificados.
- Los comandos ejecutados.
- Los resultados de pruebas.
- Los errores.
- Los pasos pendientes.
- Un resumen estructurado del agente anterior, cuando esté disponible.

### 3.3 Verificación

FlowMarshal nunca debe considerar que una tarea está terminada únicamente porque un agente lo afirma.

La finalización debe basarse en verificaciones reales:

- Compilación.
- Tests.
- Lint.
- Análisis estático.
- Docker Compose.
- Comprobaciones configuradas por proyecto.
- Revisión independiente.
- Estado Git consistente.

---

## 4. Principios de diseño

### 4.1 Local first

La primera versión funciona completamente en el ordenador del usuario.

No requiere:

- Backend remoto.
- Base de datos central.
- Cuenta propia de FlowMarshal.
- Kubernetes.
- Kafka.
- Dashboard web.
- OpenClaw.

### 4.2 Git como fuente de verdad

El estado real del trabajo está en:

- Los archivos.
- El diff.
- Los commits.
- Las ramas.
- Los worktrees.
- Los resultados de los verificadores.

Los mensajes de los agentes son información auxiliar, no la única fuente de verdad.

### 4.3 Agentes intercambiables

La lógica de FlowMarshal no debe depender de una CLI concreta.

Cada agente se integra mediante un adaptador.

### 4.4 Configuración explícita

Los nombres de modelos, flags y capacidades no deben codificarse permanentemente.

Cada adaptador debe poder configurar:

- Ejecutable.
- Argumentos interactivos.
- Argumentos no interactivos.
- Modelo.
- Formato de salida.
- Variables de entorno permitidas.
- Patrones de error.
- Patrones de límite de uso.
- Método de entrega del prompt.
- Capacidades disponibles.

### 4.5 Aislamiento

Cuando varios agentes trabajen simultáneamente, no deben editar el mismo checkout.

Cada agente obtiene:

- Su propia rama.
- Su propio Git worktree.
- Su propio directorio de ejecución.
- Su propio log.
- Su propia asignación.

### 4.6 Aprobación del usuario

FlowMarshal no debe realizar automáticamente estas acciones en el MVP:

- Push.
- Merge final sobre la rama principal.
- Eliminación de ramas.
- Despliegue.
- Acceso a servidores.
- Modificación de credenciales.
- Ejecución de comandos marcados como peligrosos.

---

## 5. Stack tecnológico definitivo

### 5.1 Núcleo

- Python 3.13 como versión base recomendada.
- `uv` para gestión del proyecto, dependencias, entornos y lockfile.
- `pyproject.toml` como fuente principal de configuración del paquete.
- Estructura `src/`.

### 5.2 CLI y experiencia de terminal

- Typer para comandos, subcomandos, argumentos y validación básica.
- Rich para tablas, estados, paneles, progreso, Markdown y logs en vivo.
- Sin TUI completa en el MVP.
- Textual podrá evaluarse en una fase posterior si una interfaz de terminal persistente aporta valor.

### 5.3 Modelos y configuración

- Pydantic para modelos de dominio serializables y validación.
- Pydantic Settings para configuración global, variables de entorno y overrides.
- PyYAML para configuración legible.
- JSON Lines para eventos incrementales.
- Markdown para informes.

### 5.4 Procesos y concurrencia

- `asyncio` como base de concurrencia.
- `asyncio.create_subprocess_exec` para procesos gestionados.
- `subprocess.Popen` o equivalente encapsulado para procesos que heredan directamente la terminal.
- `psutil` para inspección y terminación del árbol de procesos cuando sea necesario.
- Ningún comando se construirá concatenando strings.

### 5.5 Git

- Git CLI nativa.
- Sin GitPython como motor principal.
- Sin dependencia de GitHub o GitLab para el funcionamiento básico.

### 5.6 Persistencia

MVP:

- Sistema de archivos.
- YAML.
- JSONL.
- Texto.
- Markdown.

Posteriormente:

- SQLite para histórico, consultas, métricas y comparaciones.

### 5.7 Calidad

- `pytest`.
- `pytest-asyncio`.
- `pytest-cov`.
- Ruff para lint y formato.
- Mypy en modo estricto para tipado estático.
- `pre-commit` opcional cuando el proyecto esté estabilizado.

### 5.8 Distribución

Durante el desarrollo:

```powershell
uv sync
uv run flowmarshal doctor
```

Distribución inicial:

- Paquete Python instalable.
- Comando `flowmarshal` definido en `project.scripts`.
- Scripts `.cmd` y `.ps1` opcionales.

Distribución posterior:

- PyInstaller para generar `flowmarshal.exe`.
- El ejecutable debe construirse en Windows.

### 5.9 Terminal interactiva avanzada

Las interfaces completas de `claude`, `codex`, `agent` y `agy` pueden requerir una pseudoconsola de Windows.

La estrategia será:

1. Modo gestionado mediante procesos no interactivos y salida estructurada.
2. Modo interactivo básico heredando la terminal.
3. Host PTY especializado en .NET cuando sea necesario.

Componente previsto:

```text
FlowMarshal.PtyHost.exe
```

Responsabilidades:

- Crear y gestionar una sesión ConPTY.
- Lanzar una CLI interactiva.
- Transmitir entrada y salida.
- Gestionar resize de terminal.
- Propagar señales y cancelación.
- Finalizar el árbol de procesos.
- Mantener el núcleo Python independiente de detalles nativos de Windows.

El host .NET será un componente auxiliar. No contendrá lógica de tareas, Git, planificación o integración.

---

## 6. Modos de trabajo

### 6.1 Modo individual

Un agente realiza toda la tarea.

```powershell
flowmarshal start "Corregir el cálculo del IVA" --agent claude
```

Uso recomendado para tareas pequeñas.

### 6.2 Modo implementación y revisión

Un agente implementa y otro revisa.

```powershell
flowmarshal start "Añadir reintentos al cliente ERP" `
  --implementer codex `
  --reviewer claude
```

### 6.3 Modo paralelo

FlowMarshal divide la tarea en subtareas independientes.

Ejemplo:

```text
Claude       → Diseñar el cambio y actualizar documentación
Codex        → Implementar backend
Cursor       → Implementar frontend
Antigravity  → Crear pruebas y revisar integración
```

Cada agente trabaja en una rama y un worktree diferentes.

### 6.4 Modo relevo

Un agente continúa el trabajo de otro.

```powershell
flowmarshal handoff claude codex
```

### 6.5 Modo todos los agentes

El usuario podrá solicitar expresamente que participen los cuatro:

```powershell
flowmarshal plan "Implementar gestión completa de pedidos" --agents all
```

FlowMarshal deberá advertir cuando utilizar cuatro agentes sea contraproducente.

Una tarea pequeña no debería repartirse entre cuatro implementadores. La herramienta puede proponer:

```text
La tarea es demasiado pequeña para cuatro implementadores.

Propuesta:
- Codex: implementación
- Claude: revisión funcional
- Cursor: revisión del código
- Antigravity: generación y ejecución de pruebas
```

De esta forma participan los cuatro sin modificar simultáneamente los mismos archivos.

---

## 7. Flujo principal

### Paso 1: diagnóstico

```powershell
flowmarshal doctor
```

FlowMarshal verifica:

- Sistema operativo.
- Versión de Python.
- Directorio actual.
- Existencia de `git`.
- Existencia de `claude`.
- Existencia de `codex`.
- Existencia de `agent`.
- Existencia de `agy`.
- Existencia de `docker`.
- Existencia de Docker Compose.
- Si el directorio actual pertenece a un repositorio Git.
- Rama Git actual.
- Remote `origin`, cuando exista.
- Si existen cambios pendientes.
- Disponibilidad futura de `FlowMarshal.PtyHost.exe`.

Ejemplo:

```text
Git             OK
Claude          OK
Codex           OK
Cursor Agent    OK
Antigravity     OK
Docker          OK
Docker Compose  OK
PTY Host        NOT INSTALLED
Repositorio     pedidos-api
Remote origin   ssh://git@servidor/proyectos/pedidos-api.git
```

### Paso 2: inicialización

```powershell
flowmarshal init
```

Genera:

```text
.flowmarshal/
├── project.yaml
├── verification.yaml
├── instructions.md
└── .gitignore
```

### Paso 3: creación de tarea

```powershell
flowmarshal task create "Implementar gestión de devoluciones"
```

Contrato:

```yaml
id: DEV-20260806-001
title: Implementar gestión de devoluciones
description: >
  Implementar la gestión de devoluciones en backend y frontend.

repository:
  root: C:\Proyectos\pedidos
  base_branch: develop

acceptance_criteria:
  - El usuario puede solicitar una devolución
  - La API valida el estado del pedido
  - Se registra la operación en base de datos
  - Existen pruebas de backend
  - El frontend muestra el resultado

constraints:
  - No modificar contratos existentes sin aprobación
  - Mantener compatibilidad con Oracle
  - No realizar push automáticamente
```

### Paso 4: planificación

```powershell
flowmarshal plan DEV-20260806-001 --coordinator claude --agents all
```

El coordinador devuelve un plan estructurado.

FlowMarshal valida:

- Que todas las subtareas tengan un resultado concreto.
- Que no existan dependencias circulares.
- Que los agentes no tengan asignados los mismos archivos sin una razón.
- Que existan criterios de aceptación.
- Que exista una estrategia de integración.
- Que exista una estrategia de pruebas.

Ejemplo:

```text
Plan propuesto

1. Claude
   Rol: arquitectura y contrato
   Trabajo:
   - Analizar el flujo actual
   - Definir modelo de devolución
   - Preparar especificación para el resto

2. Codex
   Rol: backend
   Trabajo:
   - Crear endpoints
   - Implementar servicio
   - Añadir persistencia Oracle

3. Cursor
   Rol: frontend
   Trabajo:
   - Crear servicio Angular
   - Añadir formulario
   - Gestionar errores

4. Antigravity
   Rol: pruebas y revisión
   Trabajo:
   - Crear casos de prueba
   - Revisar contratos
   - Comprobar integración

Riesgo de conflicto: medio
Estrategia: arquitectura primero; backend y frontend después; revisión al final
```

Opciones:

```text
[A] Aprobar
[E] Editar
[R] Regenerar
[C] Cancelar
```

### Paso 5: preparación de worktrees

FlowMarshal crea una rama y un worktree por asignación:

```text
flowmarshal/DEV-20260806-001/claude
flowmarshal/DEV-20260806-001/codex
flowmarshal/DEV-20260806-001/cursor
flowmarshal/DEV-20260806-001/antigravity
flowmarshal/DEV-20260806-001/integration
```

Los worktrees se almacenan fuera del repositorio principal:

```text
%LOCALAPPDATA%\FlowMarshal\worktrees\
```

### Paso 6: ejecución

```powershell
flowmarshal run DEV-20260806-001
```

Estados posibles:

```text
PENDING
READY
RUNNING
WAITING_FOR_USER
COMPLETED
FAILED
BLOCKED
BLOCKED_QUOTA
CANCELLED
```

### Paso 7: seguimiento

```powershell
flowmarshal status
```

Ejemplo:

```text
Tarea DEV-20260806-001

Claude       COMPLETED       Arquitectura terminada
Codex        RUNNING         Implementando persistencia
Cursor       RUNNING         Creando formulario Angular
Antigravity  PENDING         Esperando backend y frontend

Integración  PENDING
Verificación PENDING
```

Logs:

```powershell
flowmarshal logs codex
flowmarshal logs cursor --follow
```

Acceso a una sesión:

```powershell
flowmarshal attach codex
```

`attach` utilizará el modo heredado o el host PTY según la capacidad disponible.

### Paso 8: checkpoint

```powershell
flowmarshal checkpoint codex
```

Contenido:

```yaml
agent: codex
task: DEV-20260806-001
status: RUNNING

branch: flowmarshal/DEV-20260806-001/codex
base_commit: 716e9d2

modified_files:
  - src/main/java/.../ReturnService.java
  - src/main/java/.../ReturnController.java

completed:
  - Endpoint de creación
  - Validación del estado del pedido

pending:
  - Persistencia de la devolución
  - Pruebas unitarias

verification:
  compilation: passed
  tests:
    passed: 42
    failed: 2

errors:
  - ReturnServiceTest falla por una dependencia no mockeada
```

### Paso 9: relevo

```powershell
flowmarshal handoff codex claude
```

El nuevo agente se inicia en el worktree y rama del agente anterior.

Recibe:

- Tarea original.
- Asignación.
- Checkpoint.
- Diff.
- Resultados de pruebas.
- Reglas del proyecto.
- Historial de errores.
- Instrucción de comprobar el estado directamente.

Prompt base:

```text
Continúa esta subtarea desde el estado actual.

No asumas que las conclusiones del agente anterior son correctas.
Inspecciona el código, el diff y los resultados de pruebas.
Conserva los cambios válidos.
Corrige cualquier estado incompleto.
No modifiques elementos fuera de la asignación sin justificarlo.
```

### Paso 10: integración

```powershell
flowmarshal integrate
```

FlowMarshal:

1. Comprueba que cada rama tenga un estado limpio.
2. Ejecuta las verificaciones propias de cada subtarea.
3. Crea commits controlados.
4. Integra los cambios en la rama de integración.
5. Detecta conflictos.
6. Solicita intervención cuando sea necesario.

Los conflictos no deben resolverse automáticamente sin revisión.

### Paso 11: verificación

```powershell
flowmarshal verify
```

Ejemplo:

```yaml
commands:
  - name: backend-tests
    working_directory: backend
    command:
      - mvnw.cmd
      - test
    timeout_seconds: 1200

  - name: frontend-tests
    working_directory: frontend
    command:
      - npm.cmd
      - test
      - --runInBand
    timeout_seconds: 1200

  - name: angular-build
    working_directory: frontend
    command:
      - npm.cmd
      - run
      - build
    timeout_seconds: 1200

  - name: docker-compose-validation
    command:
      - docker
      - compose
      - config

  - name: docker-compose-build
    command:
      - docker
      - compose
      - build
    timeout_seconds: 1800
```

Los comandos se representan como arrays. No deben construirse concatenando strings.

### Paso 12: finalización

```powershell
flowmarshal finish
```

Resultado:

```text
Tarea terminada

Rama de integración:
flowmarshal/DEV-20260806-001/integration

Agentes participantes:
- Claude
- Codex
- Cursor
- Antigravity

Verificaciones:
- Backend tests: OK
- Frontend tests: OK
- Angular build: OK
- Docker Compose config: OK
- Docker Compose build: OK

Commits preparados: 4
Push realizado: NO
```

Push explícito:

```powershell
flowmarshal finish --push origin
```

---

## 8. Arquitectura

```text
┌─────────────────────────────────────────┐
│              Typer + Rich CLI           │
│        PowerShell / CMD / Terminal      │
└───────────────────┬─────────────────────┘
                    │
┌───────────────────▼─────────────────────┐
│              Orchestrator               │
│ planificación · estados · dependencias  │
└───────┬───────────┬───────────┬─────────┘
        │           │           │
┌───────▼─────┐ ┌───▼────────┐ ┌▼──────────────┐
│ Agent       │ │ Git        │ │ Verification │
│ Registry    │ │ Workspace  │ │ Engine       │
└───────┬─────┘ └───┬────────┘ └┬──────────────┘
        │           │           │
┌───────▼───────────▼───────────▼──────────────┐
│          Async Process Supervisor            │
│ asyncio · streams · cancelación · logs       │
└───────┬──────────┬───────────┬───────────────┘
        │          │           │
   ┌────▼───┐ ┌────▼───┐ ┌────▼───┐ ┌────────▼──┐
   │ claude │ │ codex  │ │ agent  │ │ agy       │
   └────────┘ └────────┘ └────────┘ └───────────┘

Modo interactivo avanzado:

Python FlowMarshal
      │
      ▼
FlowMarshal.PtyHost.exe (.NET)
      │
      ▼
Windows ConPTY
      │
      ▼
claude / codex / agent / agy
```

---

## 9. Componentes

### 9.1 CLI

Responsable de:

- Interpretar comandos.
- Mostrar estados.
- Solicitar aprobaciones.
- Presentar logs.
- Mostrar propuestas de reparto.
- Gestionar la interacción con el usuario.

Ejemplo de estructura Typer:

```python
app = typer.Typer(no_args_is_help=True)
agent_app = typer.Typer()
task_app = typer.Typer()

app.add_typer(agent_app, name="agent")
app.add_typer(task_app, name="task")
```

### 9.2 Agent registry

Interfaz:

```python
from typing import Protocol

class AgentAdapter(Protocol):
    @property
    def id(self) -> str:
        ...

    def capabilities(self) -> "AgentCapabilities":
        ...

    async def probe(self) -> "AgentProbeResult":
        ...

    async def start(self, request: "AgentRequest") -> "AgentExecution":
        ...

    async def create_checkpoint(
        self,
        execution: "AgentExecution",
    ) -> "Checkpoint":
        ...

    async def cancel(self, execution: "AgentExecution") -> None:
        ...
```

Capacidades:

```python
class AgentCapabilities(BaseModel):
    interactive: bool
    managed_execution: bool
    structured_output: bool
    model_selection: bool
    session_resume: bool
    pty_required: bool
```

Adaptadores:

- `ClaudeAgentAdapter`
- `CodexAgentAdapter`
- `CursorAgentAdapter`
- `AntigravityAgentAdapter`
- `FakeAgentAdapter`

### 9.3 Process supervisor

Responsable de:

- Ejecutar procesos en un directorio concreto.
- Pasar variables de entorno permitidas.
- Capturar stdout y stderr.
- Transmitir logs.
- Aplicar timeout.
- Cancelar procesos.
- Gestionar procesos descendientes.
- Trabajar correctamente en Windows.
- Ejecutar sesiones interactivas.

Interfaz:

```python
class ProcessRunner(Protocol):
    async def run(
        self,
        request: "ProcessRequest",
    ) -> "ProcessResult":
        ...

    async def start(
        self,
        request: "ProcessRequest",
    ) -> "RunningProcess":
        ...
```

Modelo:

```python
class ProcessRequest(BaseModel):
    command: list[str]
    cwd: Path
    env: dict[str, str] = {}
    timeout_seconds: float | None = None
    capture_output: bool = True
    interactive: bool = False
```

### 9.4 Task manager

Gestiona:

- Contrato de tarea.
- Criterios de aceptación.
- Asignaciones.
- Dependencias.
- Estado.
- Checkpoints.
- Eventos.
- Evidencias.

### 9.5 Planner

Utiliza un agente seleccionado como coordinador.

Debe solicitar salida estructurada en JSON o YAML.

La planificación nunca se aplica directamente. Primero se valida con Pydantic y se muestra al usuario.

### 9.6 Git workspace manager

Utiliza el ejecutable real de Git.

Responsabilidades:

- Comprobar repositorio.
- Obtener rama base.
- Crear ramas.
- Crear worktrees.
- Obtener status y diff.
- Crear commits.
- Integrar ramas.
- Detectar conflictos.
- Ejecutar push cuando se autorice.

Compatible con:

- Servidor Git instalado directamente.
- GitHub.
- GitLab.
- Gitea.
- Forgejo.
- Cualquier remote Git compatible.

### 9.7 Checkpoint manager

Genera un paquete portable que permite cambiar de agente.

Debe combinar:

- Información producida por el agente.
- Información obtenida directamente de Git.
- Resultados de comandos.
- Estado de la asignación.

### 9.8 Verification engine

Cada verificación contiene:

- Nombre.
- Directorio de trabajo.
- Comando como array.
- Timeout.
- Código de salida esperado.
- Si bloquea o no la finalización.

### 9.9 Integration manager

Combina las ramas de los agentes.

Debe evitar que un agente revise exclusivamente su propio cambio.

### 9.10 PTY host .NET

Proyecto independiente:

```text
src-dotnet/
└── FlowMarshal.PtyHost/
```

Funciones:

- Lanzar un comando dentro de ConPTY.
- Recibir el directorio de trabajo.
- Recibir variables de entorno permitidas.
- Enviar eventos de sesión.
- Leer entrada del usuario.
- Emitir salida de la pseudoterminal.
- Gestionar resize.
- Cancelar la sesión.
- Finalizar procesos descendientes.

El protocolo entre Python y .NET deberá:

- Estar versionado.
- Diferenciar datos de terminal y mensajes de control.
- Soportar cancelación.
- No registrar secretos.
- Poder probarse con un programa de consola falso.
- Funcionar únicamente en localhost y sin abrir puertos públicos.

La primera implementación podrá usar named pipes o un transporte local equivalente. La decisión final se documentará mediante un ADR específico.

---

## 10. Configuración

### 10.1 Configuración global

Ruta:

```text
%USERPROFILE%\.flowmarshal\config.yaml
```

Ejemplo:

```yaml
agents:
  claude:
    executable: claude
    enabled: true
    model: null

  codex:
    executable: codex
    enabled: true
    model: null

  cursor:
    executable: agent
    enabled: true
    model: null

  antigravity:
    executable: agy
    enabled: true
    model: null

defaults:
  coordinator: claude
  integration_agent: codex
  require_approval_before_push: true
  auto_handoff_on_quota: false

storage:
  root: "${LOCALAPPDATA}\\FlowMarshal"

pty:
  enabled: true
  host_path: null
```

### 10.2 Configuración de modelos

Los nombres de modelos no se codifican.

```yaml
agents:
  claude:
    model: "modelo-configurado-por-el-usuario"

  codex:
    model: "modelo-configurado-por-el-usuario"
```

Override:

```powershell
flowmarshal run TASK-001 `
  --model claude=MODELO `
  --model codex=MODELO
```

Si una CLI no permite seleccionar modelo, el adaptador mostrará una advertencia.

---

## 11. Estructura del repositorio

```text
flowmarshal/
├── pyproject.toml
├── uv.lock
├── .python-version
├── README.md
├── PROJECT_GUIDE.md
├── CHANGELOG.md
├── docs/
│   ├── architecture.md
│   ├── task-lifecycle.md
│   ├── agent-adapters.md
│   ├── pty-host.md
│   └── adr/
│       ├── 0001-python-cli.md
│       ├── 0002-use-native-git.md
│       ├── 0003-worktree-isolation.md
│       ├── 0004-asyncio-process-supervisor.md
│       └── 0005-dotnet-conpty-host.md
├── src/
│   └── flowmarshal/
│       ├── __init__.py
│       ├── __main__.py
│       ├── cli/
│       ├── domain/
│       ├── agents/
│       │   ├── base.py
│       │   ├── registry.py
│       │   ├── claude.py
│       │   ├── codex.py
│       │   ├── cursor.py
│       │   ├── antigravity.py
│       │   └── fake.py
│       ├── orchestration/
│       ├── processes/
│       ├── git/
│       ├── workspaces/
│       ├── planning/
│       ├── checkpoints/
│       ├── verification/
│       ├── integration/
│       ├── storage/
│       ├── config/
│       └── ui/
├── src-dotnet/
│   └── FlowMarshal.PtyHost/
├── tests/
│   ├── unit/
│   ├── integration/
│   ├── e2e/
│   └── fixtures/
└── scripts/
    ├── flowmarshal.cmd
    └── flowmarshal.ps1
```

El proyecto Python será el producto principal. El proyecto .NET se compilará y distribuirá como dependencia auxiliar de Windows cuando llegue la fase PTY.

---

## 12. Persistencia

Durante el MVP se utilizarán archivos legibles.

```text
%LOCALAPPDATA%\FlowMarshal\
├── repositories/
├── worktrees/
├── tasks/
│   └── DEV-20260806-001/
│       ├── task.yaml
│       ├── plan.yaml
│       ├── state.yaml
│       ├── events.jsonl
│       ├── checkpoints/
│       ├── prompts/
│       └── logs/
└── cache/
```

Formatos:

- YAML para configuración y estados.
- JSONL para eventos.
- Texto para logs.
- Markdown para informes.

SQLite se añadirá cuando se necesiten búsquedas, métricas o muchas ejecuciones.

---

## 13. Detección de límites y errores

Cada adaptador podrá declarar patrones configurables:

```yaml
quota_detection:
  exit_codes: []
  stdout_patterns:
    - "usage limit"
    - "rate limit"
  stderr_patterns:
    - "quota"
```

Cuando se detecte un límite:

```text
Estado del agente: BLOCKED_QUOTA

Opciones:
1. Reintentar
2. Detener la asignación
3. Transferir a otro agente
4. Elegir un modelo diferente
5. Cancelar la asignación
```

El cambio automático estará desactivado inicialmente:

```yaml
auto_handoff_on_quota: false
```

---

## 14. Reparto inteligente

El plan debe considerar:

- Módulos afectados.
- Dependencias entre cambios.
- Archivos que probablemente se modificarán.
- Riesgo de conflicto.
- Necesidad de pruebas.
- Necesidad de revisión.
- Coste de coordinación.
- Tamaño de la tarea.
- Capacidad configurada de cada agente.

Reglas iniciales:

1. Una tarea pequeña no se divide entre cuatro implementadores.
2. Dos agentes no modifican el mismo archivo en paralelo salvo aprobación.
3. Backend y frontend pueden separarse cuando existe un contrato estable.
4. Las pruebas pueden asignarse de forma independiente.
5. La revisión debe realizarla un agente distinto al implementador.
6. La integración comienza cuando las dependencias están completas.
7. Una asignación debe tener una definición de terminado concreta.
8. El usuario puede editar cualquier propuesta.
9. El coordinador no debe autoasignarse siempre la implementación.
10. La participación de cuatro agentes no implica cuatro ramas de código si no aporta valor.

---

## 15. Seguridad

FlowMarshal debe cumplir estas reglas:

- No leer ni copiar tokens de los agentes.
- No almacenar contraseñas.
- No intentar evitar límites de uso.
- No manipular sesiones de autenticación.
- No ejecutar push sin autorización.
- No desplegar sin autorización.
- No ejecutar comandos mediante strings concatenados.
- No incluir secretos en logs.
- Permitir ocultar variables de entorno sensibles.
- Registrar qué agente ejecutó cada acción.
- Permitir cancelar todos los procesos.
- No modificar el checkout principal durante ejecuciones paralelas.
- Validar todas las rutas antes de eliminar worktrees.
- No aceptar rutas de borrado fuera del área gestionada.
- Limitar la comunicación del PTY host al equipo local.

---

## 16. Roadmap

### Fase 1 — Base CLI en Python

Objetivo: disponer de una aplicación ejecutable y probada.

Funciones:

- Proyecto Python con `uv`.
- Typer y Rich.
- Comando `doctor`.
- Comando `init`.
- Configuración global y de proyecto.
- Detección de `git`, `claude`, `codex`, `agent` y `agy`.
- Abstracción `ProcessRunner`.
- Abstracción `AgentAdapter`.
- Adaptador falso.
- Compatibilidad con CMD y PowerShell.
- Tests automatizados.
- Ruff y Mypy.

### Fase 2 — Tareas y checkpoints

Funciones:

- `task create`.
- Contrato YAML.
- Estado de tarea.
- Eventos JSONL.
- Checkpoints.
- `status`.
- `logs`.
- Relevo manual entre adaptadores falsos.
- Primera integración real con un agente.

### Fase 3 — Git worktrees

Funciones:

- Creación de ramas.
- Creación de worktrees.
- Limpieza controlada.
- Status y diff.
- Commits.
- Integración.
- Conflictos.
- Compatibilidad con remote Git genérico.

### Fase 4 — Planificación y reparto

Funciones:

- Coordinador configurable.
- Plan estructurado.
- Validación con Pydantic.
- Aprobación explícita de una revisión concreta.
- Edición manual, mediante revisiones inmutables.
- Dependencias y niveles paralelizables.
- Asignaciones materializadas en un único evento.
- Restricciones de rutas, con análisis conservador de solapamiento.

Implementado así: la pantalla interactiva de aprobación prevista
(`[A]/[E]/[R]/[C]`) se sustituyó por comandos separados —`plan show`,
`plan revise`, `plan regenerate`, `plan approve --revision N --yes`— porque un
menú no es guionizable, no deja historial y no permite nombrar qué revisión se
aprueba. Ver [`docs/planning-lifecycle.md`](docs/planning-lifecycle.md).

### Fase 5 — Ejecución multiagente gestionada

Funciones:

- Ejecución paralela.
- Seguimiento por agente.
- Cancelación.
- Logs.
- Relevo.
- Detección de límite.
- Selección de modelo configurable.
- Modos no interactivos y salida estructurada.

Implementado así: los cuatro adaptadores existen, y lo que cada uno puede hacer
lo determina el sondeo de la CLI instalada en cada máquina (ADR-0013), no una
lista fija. Para *escribir* hace falta además un modo acotado al workspace:
FlowMarshal no pasa flags de bypass, así que un proveedor puede quedar como
`READ_ONLY_HEADLESS` o `INTERACTIVE_REQUIRED` hasta la fase 6 (ADR-0016).
Además, terminar un proceso con éxito no completa una asignación: la deja
pendiente de aceptación humana hasta que la fase 7 traiga la verificación
(ADR-0014). Ver [`docs/managed-execution.md`](docs/managed-execution.md).

### Fase 6 — PTY interactivo

Funciones:

- Modo interactivo heredando terminal.
- Proyecto `FlowMarshal.PtyHost`.
- ConPTY.
- `attach`.
- Resize.
- Cancelación.
- Captura de eventos.
- Pruebas con procesos falsos.

### Fase 7 — Integración y verificación

Funciones:

- Integración de ramas.
- Verificadores configurables.
- Revisión independiente.
- Informe final.
- Preparación de push.

### Fase 8 — Docker Compose local

Funciones:

- Validar configuración.
- Construir imágenes.
- Levantar entorno local.
- Ejecutar health checks.
- Capturar logs.
- Detener el entorno.

### Fase futura — Despliegue remoto

No forma parte del MVP.

Posibles integraciones:

- OpenSSH de Windows.
- PuTTY `plink.exe`.
- Scripts remotos.
- Docker Compose remoto.
- Confirmación antes de desplegar.
- Health checks.
- Rollback.
- Registro de versión desplegada.

---

## 17. Criterios de aceptación del MVP útil

La primera versión realmente utilizable estará terminada cuando permita:

1. Ejecutarse en Windows desde PowerShell y CMD.
2. Detectar las cuatro CLIs.
3. Crear una tarea.
4. Solicitar a un agente un plan estructurado.
5. Mostrar y editar la propuesta de reparto.
6. Crear ramas y worktrees independientes.
7. Ejecutar al menos dos agentes simultáneamente.
8. Ejecutar los cuatro agentes cuando el usuario lo solicite.
9. Mostrar el estado y los logs de cada agente.
10. Crear un checkpoint.
11. Transferir una asignación a otro agente.
12. Integrar las ramas.
13. Ejecutar verificaciones reales.
14. Generar un informe final.
15. Preparar una rama para push.
16. No realizar push ni despliegue sin aprobación.
17. Permitir una sesión interactiva mediante el modo heredado o el PTY host.

---

## 18. Primer entregable

El primer entregable no debe intentar coordinar todavía las cuatro herramientas reales.

Debe establecer una base sólida:

```text
flowmarshal --version
flowmarshal doctor
flowmarshal init
flowmarshal config show
flowmarshal agent list
flowmarshal agent probe claude
flowmarshal agent probe codex
flowmarshal agent probe cursor
flowmarshal agent probe antigravity
```

También debe incluir:

- `FakeAgentAdapter`.
- `FakeProcessRunner`.
- Repositorios Git temporales en tests.
- Tests de rutas con espacios en Windows.
- Timeouts.
- Captura de stdout y stderr.
- Configuración global y local.
- Generación de los archivos `.flowmarshal`.

El host PTY .NET no se implementará en esta primera iteración. Solo se documentará su contrato y su ADR.

---

## 19. Ejemplo final de uso

```powershell
cd C:\Proyectos\aplicacion-corporativa

flowmarshal doctor
flowmarshal init

flowmarshal start `
  "Añadir gestión de incidencias con backend, pantalla Angular y pruebas" `
  --coordinator claude `
  --agents all
```

FlowMarshal responde:

```text
La tarea puede dividirse.

Claude
- Analizar arquitectura
- Definir contrato
- Revisar resultado final

Codex
- Implementar backend

Cursor
- Implementar frontend Angular

Antigravity
- Crear pruebas y comprobar integración

Se crearán cuatro worktrees.
No se realizará push automáticamente.

¿Aprobar el plan? [A/E/R/C]
```

Tras aprobar:

```powershell
flowmarshal run
flowmarshal status
flowmarshal logs codex --follow
flowmarshal checkpoint codex
flowmarshal handoff codex claude
flowmarshal integrate
flowmarshal verify
flowmarshal finish
```

Resultado:

```text
Rama preparada:
flowmarshal/DEV-20260806-001/integration

Verificación:
Backend tests       OK
Frontend tests      OK
Angular build       OK
Docker build        OK

Push pendiente de autorización.
```
