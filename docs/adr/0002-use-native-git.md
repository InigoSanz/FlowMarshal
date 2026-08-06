# ADR-0002 — Usar el ejecutable `git` nativo

- **Estado**: aceptada
- **Fecha**: 2026-08-06
- **Fase**: 1

## Contexto

FlowMarshal necesita leer el estado de un repositorio y, a partir de la fase 3,
crear ramas y worktrees, hacer commits, integrar ramas y detectar conflictos.

El entorno objetivo del usuario es un **servidor Git instalado directamente**,
accedido mediante el remote configurado en cada proyecto. No hay GitHub ni
GitLab en el flujo, ni debe haberlo como requisito.

## Alternativas consideradas

**GitPython** — API cómoda en Python. Descartada como motor principal:

- envuelve el mismo ejecutable, añadiendo una capa que puede quedarse atrás;
- su gestión de recursos ha causado históricamente fugas de descriptores en
  procesos de larga vida;
- el soporte de worktrees es más débil que el de la CLI, y los worktrees son el
  mecanismo central de aislamiento de FlowMarshal (ver
  [ADR-0003](0003-worktree-isolation.md));
- introduce una segunda forma de lanzar procesos, fuera del `ProcessRunner`,
  que es exactamente lo que la arquitectura quiere evitar.

**pygit2 / libgit2** — Sin proceso externo, rápida. Descartada porque exige un
binario compilado, su soporte de worktrees es incompleto y no reproduce
fielmente el comportamiento de configuración, hooks y credenciales que el
usuario ya tiene funcionando con su servidor Git.

**API de GitHub/GitLab** — Descartada de plano: el requisito explícito es no
depender de ninguna forja concreta.

## Decisión

FlowMarshal ejecuta el comando **`git` instalado en el sistema**, siempre a través
de `ProcessRunner`, siempre con listas de argumentos.

```python
await runner.run(ProcessRequest(
    command=["git", "status", "--porcelain"],
    cwd=repository_root,
    timeout_seconds=20.0,
))
```

Reglas asociadas:

- **Nunca** se concatenan cadenas para formar un comando.
- Se prefieren formatos estables para máquina: `--porcelain`, `rev-parse`,
  `--show-toplevel`. Nunca se analiza la salida pensada para humanos.
- El nombre del ejecutable es configurable, para instalaciones fuera del `PATH`.
- Todos los comandos llevan timeout: un `git` bloqueado en una unidad de red o
  esperando credenciales no puede colgar `flowmarshal doctor`.
- Un fallo de git es un `ProcessResult` con código de salida, no una excepción.

## Consecuencias

**Positivas**

- Se hereda exactamente la configuración del usuario: credenciales, hooks,
  `core.autocrlf`, `safe.directory`, `.gitconfig`.
- Compatible con cualquier remote Git: servidor propio, Gitea, Forgejo, GitHub,
  GitLab.
- El soporte de worktrees es el completo de la CLI.
- `GitCliClient` se prueba entero con `FakeProcessRunner`, sin repositorio.
- Un solo camino hacia el sistema operativo, con un solo sitio donde aplicar
  timeout, cancelación y registro.

**Negativas**

- Hay que analizar salida de texto. Mitigado usando siempre formatos porcelana
  y fijando en pruebas la lista exacta de argumentos de cada comando.
- Coste de un proceso por consulta. Mitigado en `doctor` memoizando el estado
  del repositorio: 5 invocaciones en lugar de 20.
- Git debe estar instalado. Es un requisito razonable y `doctor` lo comprueba
  como primera fila de su tabla.

**Neutras**

- Diferencias de comportamiento entre versiones de git. `doctor` muestra
  `git --version` para que cualquier informe de error incluya ese dato.
