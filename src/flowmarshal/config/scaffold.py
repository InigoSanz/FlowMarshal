"""Generation of the ``.flowmarshal`` directory for ``flowmarshal init``.

Existing files are never touched unless ``force`` is set: a project's
``instructions.md`` is hand-written content, and silently clobbering it would
be the single most annoying thing this command could do.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from flowmarshal.config.paths import (
    INSTRUCTIONS_FILENAME,
    PROJECT_CONFIG_FILENAME,
    VERIFICATION_FILENAME,
    project_config_dir,
)

__all__ = ["InitResult", "ScaffoldFile", "build_scaffold", "initialize_project"]

logger = logging.getLogger(__name__)

_PROJECT_YAML = """\
# FlowMarshal - configuracion de proyecto
#
# Se fusiona sobre %USERPROFILE%\\.flowmarshal\\config.yaml y tiene prioridad.
# Comprueba el resultado efectivo con: flowmarshal config show
version: 1

project:
  name: {project_name}
  # Rama desde la que se crearan las ramas de los agentes (fase 3).
  base_branch: {base_branch}

# Descomenta solo lo que quieras cambiar respecto a la configuracion global.
# La fusion es profunda: definir un agente aqui NO elimina a los demas.
# Para desactivar un agente usa 'enabled: false', no lo borres.
# Los nombres de modelo no estan codificados en FlowMarshal: se configuran aqui.
agents: {{}}
#  claude:
#    enabled: true
#    model: null
#  codex:
#    enabled: true
#  cursor:
#    executable: agent
#  antigravity:
#    executable: agy

defaults:
  coordinator: claude
  integration_agent: codex
  require_approval_before_push: true
  auto_handoff_on_quota: false
"""

_VERIFICATION_YAML = """\
# FlowMarshal - verificaciones del proyecto
#
# Cada comando se declara como una LISTA de argumentos, nunca como una cadena.
# Se ejecutan con el motor de verificacion (fase 7) y deciden si una tarea
# puede darse por terminada; la afirmacion de un agente no basta.
#
# Campos por comando:
#   name               identificador visible en los informes
#   command            lista de argumentos, p. ej. ["npm.cmd", "test"]
#   working_directory  relativo a la raiz del repositorio (opcional)
#   timeout_seconds    limite de ejecucion (por defecto 600)
#   expected_exit_code codigo de salida considerado correcto (por defecto 0)
#   blocking           si false, un fallo no impide finalizar (por defecto true)
version: 1

commands: []

# Ejemplos reales para los stacks habituales:
#
# commands:
#   - name: backend-tests
#     working_directory: backend
#     command: ["mvnw.cmd", "test"]
#     timeout_seconds: 1200
#
#   - name: frontend-tests
#     working_directory: frontend
#     command: ["npm.cmd", "test", "--", "--runInBand"]
#     timeout_seconds: 1200
#
#   - name: docker-compose-config
#     command: ["docker", "compose", "config"]
#     timeout_seconds: 120
"""

_INSTRUCTIONS_MD = """\
# Instrucciones de proyecto para los agentes

FlowMarshal entrega este archivo a cada agente (`claude`, `codex`, `agent`, `agy`)
junto con la tarea y el estado de Git. Escribelo pensando en alguien competente
que acaba de llegar al repositorio.

## Contexto

<!-- Que es este proyecto y para quien. -->

## Stack

<!-- Lenguajes, frameworks, base de datos, herramientas de build. -->

## Como construir y probar

<!-- Comandos exactos. Deben coincidir con .flowmarshal/verification.yaml. -->

## Convenciones

<!-- Estilo, nomenclatura, estructura de carpetas, formato de commits. -->

## Restricciones

- No hacer push sin autorizacion explicita.
- No modificar contratos publicos sin aprobacion.
<!-- Anade aqui las reglas propias del proyecto. -->

## Zonas sensibles

<!-- Archivos o modulos que requieren revision humana. -->
"""

_GITIGNORE = """\
# Estado local generado por FlowMarshal. La configuracion (project.yaml,
# verification.yaml, instructions.md) SI debe versionarse.
state/
logs/
checkpoints/
runs/
*.log
*.jsonl
"""


@dataclass(frozen=True, slots=True)
class ScaffoldFile:
    """A file ``flowmarshal init`` knows how to create."""

    name: str
    content: str


@dataclass(frozen=True, slots=True)
class InitResult:
    """What ``flowmarshal init`` actually did."""

    directory: Path
    created: tuple[Path, ...]
    overwritten: tuple[Path, ...]
    skipped: tuple[Path, ...]

    @property
    def changed(self) -> bool:
        """True when anything was written."""
        return bool(self.created or self.overwritten)


def build_scaffold(project_root: Path, *, base_branch: str = "main") -> tuple[ScaffoldFile, ...]:
    """Render the files for ``project_root``.

    The project name defaults to the directory name, which is right often
    enough to be useful and trivial to change afterwards.
    """
    return (
        ScaffoldFile(
            name=PROJECT_CONFIG_FILENAME,
            content=_PROJECT_YAML.format(
                project_name=project_root.name or "flowmarshal-project",
                base_branch=base_branch,
            ),
        ),
        ScaffoldFile(name=VERIFICATION_FILENAME, content=_VERIFICATION_YAML),
        ScaffoldFile(name=INSTRUCTIONS_FILENAME, content=_INSTRUCTIONS_MD),
        ScaffoldFile(name=".gitignore", content=_GITIGNORE),
    )


def initialize_project(
    project_root: Path,
    *,
    force: bool = False,
    base_branch: str = "main",
) -> InitResult:
    """Create ``<project_root>/.flowmarshal`` and its files.

    Args:
        project_root: Repository root.
        force: Overwrite files that already exist.
        base_branch: Value written to ``project.base_branch``.

    Returns:
        Which files were created, overwritten or left alone.
    """
    directory = project_config_dir(project_root)
    directory.mkdir(parents=True, exist_ok=True)

    created: list[Path] = []
    overwritten: list[Path] = []
    skipped: list[Path] = []

    for scaffold_file in build_scaffold(project_root, base_branch=base_branch):
        target = directory / scaffold_file.name
        if target.exists():
            if not force:
                logger.debug("Keeping existing %s", target)
                skipped.append(target)
                continue
            overwritten.append(target)
        else:
            created.append(target)
        # newline="\n" keeps the files identical across CMD, PowerShell and CI.
        target.write_text(scaffold_file.content, encoding="utf-8", newline="\n")

    return InitResult(
        directory=directory,
        created=tuple(created),
        overwritten=tuple(overwritten),
        skipped=tuple(skipped),
    )
